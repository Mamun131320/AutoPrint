"""Auto Print — Local Wi-Fi Print Queue & Shop Management Flask Application."""

from __future__ import annotations

import io
import os
import logging
import secrets
import shutil
import tempfile
from functools import wraps
from pathlib import Path
from logging.handlers import RotatingFileHandler
from typing import Any

from flask import (
    Flask,
    Response,
    abort,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from PIL import Image, ImageOps, UnidentifiedImageError

from config import (
    DATA_DIR,
    DEFAULT_HOST,
    DEFAULT_PORT,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_REJECTED,
    PHOTO_COPY_PRICES,
    PHOTO_UPLOADS_DIR,
    REPORTS_DIR,
    STAGING_DIR,
    UPLOADS_DIR,
)
from services import background_workers, excel_logger, file_processor, network_utils, printer_manager
from services import database as db

SHOP_LOGO_PATH = DATA_DIR / "shop_logo.png"


def create_app(port: int = DEFAULT_PORT) -> Flask:
    app = Flask(__name__)
    # Explicitly allow unlimited upload file sizes as required
    app.config["MAX_CONTENT_LENGTH"] = None
    app.config["APP_PORT"] = int(port)

    db.init_db()
    secret = db.get_setting("flask_secret_key", "")
    if not secret:
        secret = secrets.token_hex(32)
        db.update_settings({"flask_secret_key": secret})
    app.secret_key = secret
    if os.name == "nt" and db.get_setting("start_with_windows", "0") == "1":
        from services.tray_app import set_startup_enabled

        try:
            set_startup_enabled(True)
        except OSError:
            app.logger.exception("Could not migrate Auto Print's Windows startup entry.")

    # Ensure today's Excel report exists and sync initial Windows printers
    excel_logger.ensure_today_excel_exists()
    printer_manager.get_printers_with_live_status()
    background_workers.start_background_workers()

    # -----------------------------------------------------------------------
    # Helpers
    # -----------------------------------------------------------------------

    def _get_client_ip() -> str:
        return (request.remote_addr or "127.0.0.1").strip()

    def _get_device_id() -> str:
        header_id = (request.headers.get("X-Device-Id") or "").strip()
        cookie_id = (request.cookies.get("city_device_id") or "").strip()
        val = header_id or cookie_id
        if not val:
            val = secrets.token_hex(12)
        return val[:64]

    def _attach_device_cookie(resp: Response, device_id: str) -> Response:
        if request.cookies.get("city_device_id") != device_id:
            resp.set_cookie(
                "city_device_id",
                device_id,
                max_age=60 * 60 * 24 * 365,
                httponly=False,
                samesite="Lax",
            )
        return resp

    def _shop_logo_url() -> str:
        if not SHOP_LOGO_PATH.is_file():
            return ""
        return url_for("shop_logo", v=SHOP_LOGO_PATH.stat().st_mtime_ns)

    def _configured_upload_directory() -> Path:
        return Path(db.get_setting("upload_directory", str(UPLOADS_DIR))).expanduser()

    def _is_localhost() -> bool:
        ip = _get_client_ip()
        return ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _is_admin_authorized() -> bool:
        if _is_localhost():
            return True
        allow_remote = db.get_setting("allow_remote_admin", "0") == "1"
        admin_pin = db.get_setting("admin_pin", "").strip()
        if not allow_remote or not admin_pin:
            return False
        return bool(session.get("admin_authed"))

    def admin_required_page(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not _is_admin_authorized():
                allow_remote = db.get_setting("allow_remote_admin", "0") == "1" and bool(
                    db.get_setting("admin_pin", "").strip()
                )
                return render_template(
                    "admin_login.html",
                    remote_enabled=allow_remote,
                    shop_name=db.get_setting("shop_name", "City Computer"),
                    error=None,
                ), 401
            return fn(*args, **kwargs)

        return wrapper

    def admin_required_api(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not _is_admin_authorized():
                return jsonify({"error": "Admin access is restricted to the shop PC or PIN login."}), 401
            return fn(*args, **kwargs)

        return wrapper

    def _serialize_customer_job(job: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": job["id"],
            "token_number": job["token_number"],
            "token_display": f"#{job['token_number']}",
            "job_uuid": job["job_uuid"],
            "original_filename": job["original_filename"],
            "file_type": job["file_type"],
            "upload_kind": job.get("upload_kind", "document"),
            "photo_kind": job.get("photo_kind", ""),
            "file_ext": job["file_ext"],
            "total_pages": job["total_pages"],
            "page_range_str": job["page_range_str"],
            "page_range_skipped": bool(job["page_range_skipped"]),
            "selected_pages_count": job["selected_pages_count"],
            "color_mode": job["color_mode"],
            "print_side": job["print_side"],
            "copies": job["copies"],
            "sheets_per_copy": job["sheets_per_copy"],
            "total_sheets": job["total_sheets"],
            "rate_per_sheet": job["rate_per_sheet"],
            "total_cost": job["total_cost"],
            "assigned_printer": job.get("assigned_printer"),
            "status": job["status"],
            "status_note": job.get("status_note") or "",
            "file_status": job["file_status"],
            "created_at": job["created_at"],
            "approved_at": job.get("approved_at"),
            "printed_at": job.get("printed_at"),
            "file_deleted_at": job.get("file_deleted_at"),
        }

    # -----------------------------------------------------------------------
    # Customer Mobile Web Routes
    # -----------------------------------------------------------------------

    @app.get("/shop-logo")
    def shop_logo():
        if not SHOP_LOGO_PATH.is_file():
            abort(404)
        return send_file(str(SHOP_LOGO_PATH), mimetype="image/png", max_age=0)

    @app.get("/")
    def mobile_index():
        color_rate, bw_rate = db.get_pricing_rates()
        cooldown_seconds = int(float(db.get_setting("cooldown_seconds", "180") or 180))
        shop_name = db.get_setting("shop_name", "City Computer")
        return render_template(
            "mobile.html",
            shop_name=shop_name,
            shop_logo_url=_shop_logo_url(),
            color_rate=color_rate,
            bw_rate=bw_rate,
            cooldown_seconds=cooldown_seconds,
            initial_ticket_uuid="",
        )

    @app.get("/ticket/<job_uuid>")
    def mobile_ticket_view(job_uuid: str):
        color_rate, bw_rate = db.get_pricing_rates()
        cooldown_seconds = int(float(db.get_setting("cooldown_seconds", "180") or 180))
        shop_name = db.get_setting("shop_name", "City Computer")
        return render_template(
            "mobile.html",
            shop_name=shop_name,
            shop_logo_url=_shop_logo_url(),
            color_rate=color_rate,
            bw_rate=bw_rate,
            cooldown_seconds=cooldown_seconds,
            initial_ticket_uuid=job_uuid,
        )

    @app.get("/api/customer/config")
    def api_customer_config():
        client_ip = _get_client_ip()
        device_id = _get_device_id()
        color_rate, bw_rate = db.get_pricing_rates()
        cooldown = db.check_rate_limit(client_ip, device_id)
        resp = jsonify(
            {
                "shop_name": db.get_setting("shop_name", "City Computer"),
                "color_rate": color_rate,
                "bw_rate": bw_rate,
                "cooldown": cooldown,
                "device_id": device_id,
            }
        )
        return _attach_device_cookie(resp, device_id)

    @app.get("/api/customer/cooldown")
    def api_customer_cooldown():
        client_ip = _get_client_ip()
        device_id = _get_device_id()
        cooldown = db.check_rate_limit(client_ip, device_id)
        resp = jsonify(cooldown)
        return _attach_device_cookie(resp, device_id)

    @app.post("/api/customer/upload")
    def api_customer_upload():
        client_ip = _get_client_ip()
        device_id = _get_device_id()

        uploads = request.files.getlist("files") or request.files.getlist("file")
        uploads = [upload for upload in uploads if upload and upload.filename]
        if not uploads:
            return jsonify({"error": "No file selected."}), 400
        upload_kind = (request.form.get("upload_kind") or "document").strip().lower()
        photo_kind = (request.form.get("photo_kind") or "").strip().lower()
        if upload_kind not in ("document", "photo"):
            return jsonify({"error": "Choose Document or Picture."}), 400
        if upload_kind == "photo":
            if len(uploads) != 1:
                return jsonify({"error": "Upload one picture per photo request."}), 400
            if photo_kind not in ("passport", "stamp", "ask_admin"):
                return jsonify({"error": "Choose Passport size, Stamp size, or Ask admin."}), 400
        elif photo_kind:
            return jsonify({"error": "Photo type is only valid for picture requests."}), 400

        names = [file_processor.sanitize_display_filename(upload.filename) for upload in uploads]
        staging_paths: list[Path] = []
        staging_path: Path | None = None
        try:
            file_info = []
            for upload, name in zip(uploads, names):
                ext, stored_filename = file_processor.build_stored_filename(name)
                if not file_processor.is_allowed_extension(ext):
                    if ext in ("xls", "xlsx"):
                        raise ValueError("Excel files are not supported. Please upload a Word, PDF, or image file.")
                    raise ValueError(
                        f"Unsupported file '.{ext}'. Please upload DOC, DOCX, PDF, JPG, PNG, or WEBP."
                    )
                if upload_kind == "photo" and ext not in ("jpg", "jpeg", "png", "webp"):
                    raise ValueError("Picture requests must contain a JPG, PNG, or WEBP image.")
                if upload_kind == "document" and request.form.get("upload_kind") and ext in (
                    "jpg", "jpeg", "png", "webp"
                ):
                    raise ValueError("Choose Picture for image files.")
                path = STAGING_DIR / stored_filename
                staging_paths.append(path)
                upload.save(str(path))
                if path.stat().st_size <= 0:
                    raise ValueError(f"Uploaded file '{name}' is empty.")
                if ext in ("doc", "docx"):
                    converted_path = path.with_suffix(".pdf")
                    file_processor.convert_word_to_pdf(path, converted_path)
                    staging_paths.append(converted_path)
                    path.unlink()
                    staging_paths.remove(path)
                    path = converted_path
                    ext = "pdf"
                    stored_filename = converted_path.name
                file_info.append(file_processor.inspect_uploaded_file(path, ext))

            if len(uploads) == 1:
                staging_path = staging_paths[0]
                info = file_info[0]
                original_filename = names[0]
                size_bytes = staging_path.stat().st_size
            else:
                original_filename = ", ".join(names)
                _, stored_filename = file_processor.build_stored_filename("batch.pdf")
                ext = "pdf"
                staging_path = STAGING_DIR / stored_filename
                total_pages = file_processor.combine_files_as_pdf(staging_paths, staging_path)
                info = {"file_type": "pdf", "total_pages": total_pages}
                size_bytes = staging_path.stat().st_size
                for path in staging_paths:
                    file_processor.remove_file_safely(str(path))
                staging_paths.clear()
        except ValueError as exc:
            for path in staging_paths:
                file_processor.remove_file_safely(str(path))
            if staging_path:
                file_processor.remove_file_safely(str(staging_path))
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            for path in staging_paths:
                file_processor.remove_file_safely(str(path))
            if staging_path:
                file_processor.remove_file_safely(str(staging_path))
            return jsonify({"error": f"Upload processing failed: {exc}"}), 500

        # Remove superseded staging token if customer re-uploaded in Step 1
        prev_token = (request.form.get("previous_upload_token") or "").strip()
        if prev_token:
            old_st = db.delete_staging_upload(prev_token)
            if old_st:
                file_processor.remove_file_safely(old_st.get("file_path"))

        upload_token = secrets.token_hex(16)
        staging = db.save_staging_upload(
            upload_token=upload_token,
            client_ip=client_ip,
            device_id=device_id,
            original_filename=original_filename,
            stored_filename=stored_filename,
            file_path=str(staging_path),
            file_ext=ext,
            file_type=info["file_type"],
            file_size_bytes=size_bytes,
            total_pages=info["total_pages"],
            upload_kind=upload_kind,
            photo_kind=photo_kind,
        )

        resp = jsonify(
            {
                "upload_token": staging["upload_token"],
                "original_filename": staging["original_filename"],
                "file_type": staging["file_type"],
                "file_ext": staging["file_ext"],
                "file_size_bytes": staging["file_size_bytes"],
                "total_pages": staging["total_pages"],
                "file_count": len(uploads),
                "upload_kind": upload_kind,
                "photo_kind": photo_kind,
            }
        )
        return _attach_device_cookie(resp, device_id), 201

    @app.post("/api/customer/validate-pages")
    def api_customer_validate_pages():
        data = request.get_json(silent=True) or {}
        total_pages = int(data.get("total_pages") or 1)
        range_str = data.get("page_range", "")
        try:
            pages, normalized = file_processor.parse_page_range(range_str, total_pages)
            return jsonify(
                {
                    "valid": True,
                    "selected_pages": pages,
                    "selected_pages_count": len(pages),
                    "normalized_range": normalized,
                }
            )
        except ValueError as exc:
            return jsonify({"valid": False, "error": str(exc)}), 400

    @app.post("/api/customer/submit")
    def api_customer_submit():
        client_ip = _get_client_ip()
        device_id = _get_device_id()
        data = request.get_json(silent=True) or {}

        # Strict 3-minute rate limiting check per user/device/IP
        cooldown = db.check_rate_limit(client_ip, device_id)
        if not cooldown["allowed"]:
            resp = jsonify(
                {
                    "error": (
                        "Please wait before sending another print request. "
                        f"Cooldown remaining: {cooldown['retry_after_seconds']} seconds."
                    ),
                    "cooldown": cooldown,
                }
            )
            return _attach_device_cookie(resp, device_id), 429

        upload_token = (data.get("upload_token") or "").strip()
        staging = db.get_staging_upload(upload_token)
        if not staging or not Path(staging["file_path"]).is_file():
            return jsonify({"error": "Your uploaded file expired. Please upload it again in Step 1."}), 400
        if staging.get("upload_kind") == "photo":
            page_range_skipped = True
            raw_page_range = ""
        else:
            page_range_skipped = bool(data.get("page_range_skipped", False))
            raw_page_range = "" if page_range_skipped else (data.get("page_range") or "")

        try:
            selected_pages, display_range = file_processor.parse_page_range(
                raw_page_range, staging["total_pages"]
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        if page_range_skipped:
            display_range = "ALL"

        color_mode = data.get("color_mode")
        if color_mode not in ("bw", "color"):
            return jsonify({"error": "Please select Black & White or Color."}), 400

        print_side = data.get("print_side")
        if print_side not in ("single", "double"):
            return jsonify({"error": "Please select Single-Sided or Double-Sided."}), 400

        try:
            copies = int(data.get("copies", 1))
        except (TypeError, ValueError):
            copies = 1
        if copies < 1 or copies > 500:
            return jsonify({"error": "Copies must be between 1 and 500."}), 400
        is_photo = staging.get("upload_kind") == "photo"
        if is_photo and copies not in PHOTO_COPY_PRICES:
            return jsonify({"error": "Choose either 2 copies for 30 BDT or 4 copies for 40 BDT."}), 400

        final_directory = (
            PHOTO_UPLOADS_DIR
            if staging.get("upload_kind") == "photo"
            else _configured_upload_directory()
        )
        try:
            final_directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return jsonify({"error": f"Could not access upload directory: {exc}"}), 500
        final_path = final_directory / staging["stored_filename"]
        if Path(staging["file_path"]).resolve() != final_path.resolve():
            shutil.move(staging["file_path"], str(final_path))

        predicted_printer = printer_manager.preview_routed_printer({"color_mode": color_mode})

        job = db.create_job_from_staging(
            staging=staging,
            final_file_path=str(final_path),
            final_stored_filename=staging["stored_filename"],
            page_range_str=display_range,
            page_range_skipped=page_range_skipped,
            selected_pages=selected_pages,
            color_mode=color_mode,
            print_side=print_side,
            copies=copies,
            total_cost_override=PHOTO_COPY_PRICES[copies] if is_photo else None,
            assigned_printer_hint=predicted_printer,
        )

        new_cooldown = db.check_rate_limit(client_ip, device_id)
        resp = jsonify(
            {
                "job": _serialize_customer_job(job),
                "cooldown": new_cooldown,
            }
        )
        return _attach_device_cookie(resp, device_id), 201

    @app.get("/api/customer/jobs/<job_uuid>")
    def api_customer_job_status(job_uuid: str):
        job = db.get_job_by_uuid(job_uuid.strip())
        if not job:
            return jsonify({"error": "Print request not found."}), 404
        return jsonify({"job": _serialize_customer_job(job)})

    # -----------------------------------------------------------------------
    # Admin Auth Routes
    # -----------------------------------------------------------------------

    @app.post("/admin/login")
    def admin_login():
        pin = (request.form.get("pin") or "").strip()
        allow_remote = db.get_setting("allow_remote_admin", "0") == "1"
        expected_pin = db.get_setting("admin_pin", "").strip()
        if allow_remote and expected_pin and secrets.compare_digest(pin, expected_pin):
            session["admin_authed"] = True
            return redirect(url_for("admin_dashboard_page"))
        return (
            render_template(
                "admin_login.html",
                remote_enabled=allow_remote and bool(expected_pin),
                shop_name=db.get_setting("shop_name", "City Computer"),
                error="Incorrect Admin PIN.",
            ),
            401,
        )

    @app.post("/admin/logout")
    def admin_logout():
        session.pop("admin_authed", None)
        return redirect(url_for("admin_dashboard_page"))

    # -----------------------------------------------------------------------
    # Admin Dashboard & API Routes
    # -----------------------------------------------------------------------

    @app.get("/admin")
    @admin_required_page
    def admin_dashboard_page():
        return render_template(
            "admin.html",
            shop_name=db.get_setting("shop_name", "City Computer"),
            shop_logo_url=_shop_logo_url(),
        )

    @app.get("/api/admin/dashboard")
    @admin_required_api
    def api_admin_dashboard():
        filter_status = (request.args.get("filter") or "all").strip().lower()
        if filter_status not in ("all", "active", "history"):
            filter_status = "all"

        settings = db.get_all_settings()
        all_printers = printer_manager.get_printers_with_live_status()
        printers = [p for p in all_printers if p["is_active"]]
        net = network_utils.get_shop_network_info(
            port=app.config["APP_PORT"],
            preferred_ip=settings.get("preferred_ip", ""),
        )
        summary = db.get_today_summary()
        cooldowns = db.list_active_cooldowns()
        cooldown_by_ident = {c["identifier"]: c["remaining_seconds"] for c in cooldowns}

        jobs = db.list_jobs(filter_status)
        enriched_jobs = []
        for j in jobs:
            item = dict(j)
            if j["status"] == "Waiting for Approval":
                item["predicted_printer"] = printer_manager.preview_routed_printer(j, printers=printers)
            else:
                item["predicted_printer"] = j.get("assigned_printer")
            ip_rem = cooldown_by_ident.get(f"ip:{j['client_ip']}", 0)
            dev_rem = cooldown_by_ident.get(f"dev:{j['device_id']}", 0)
            item["user_cooldown_remaining"] = max(ip_rem, dev_rem)
            enriched_jobs.append(item)

        return jsonify(
            {
                "network": net,
                "summary": summary,
                "printers": printers,
                "all_printers": all_printers,
                "win32_available": printer_manager.WIN32_AVAILABLE,
                "jobs": enriched_jobs,
                "cooldowns": cooldowns,
                "reports": excel_logger.list_report_files(),
                "settings": {
                    "shop_name": settings.get("shop_name", "City Computer"),
                    "color_rate": settings.get("color_rate", "5"),
                    "bw_rate": settings.get("bw_rate", "2"),
                    "cooldown_seconds": settings.get("cooldown_seconds", "180"),
                    "auto_delete_minutes": settings.get("auto_delete_minutes", "60"),
                    "auto_delete_enabled": settings.get("auto_delete_enabled", "1") == "1",
                    "upload_directory": settings.get("upload_directory", str(UPLOADS_DIR)),
                    "photo_upload_directory": str(PHOTO_UPLOADS_DIR),
                    "preferred_ip": settings.get("preferred_ip", ""),
                    "allow_remote_admin": settings.get("allow_remote_admin", "0") == "1",
                    "has_admin_pin": bool(settings.get("admin_pin", "").strip()),
                    "start_with_windows": settings.get("start_with_windows", "0") == "1",
                    "has_shop_logo": SHOP_LOGO_PATH.is_file(),
                },
            }
        )

    @app.get("/api/admin/qr.png")
    @admin_required_api
    def api_admin_qr_png():
        preferred_ip = (request.args.get("ip") or db.get_setting("preferred_ip", "")).strip()
        net = network_utils.get_shop_network_info(
            port=app.config["APP_PORT"],
            preferred_ip=preferred_ip,
        )
        png_bytes = network_utils.generate_qr_png_bytes(net["local_url"])
        return Response(png_bytes, mimetype="image/png")

    # -----------------------------------------------------------------------
    # Admin Printer Management
    # -----------------------------------------------------------------------

    @app.post("/api/admin/printers/refresh")
    @admin_required_api
    def api_admin_printers_refresh():
        printers = printer_manager.get_printers_with_live_status()
        return jsonify(
            {
                "printers": [p for p in printers if p["is_active"]],
                "all_printers": printers,
                "win32_available": printer_manager.WIN32_AVAILABLE,
            }
        )

    @app.post("/api/admin/printers/update")
    @admin_required_api
    def api_admin_printers_update():
        data = request.get_json(silent=True) or {}
        name = (data.get("name") or "").strip()
        if not name or not db.get_printer_db(name):
            return jsonify({"error": "Printer not found."}), 404

        role = data.get("role")
        if role is not None and role not in ("color", "bw", "unassigned"):
            return jsonify({"error": "Invalid printer role."}), 400

        is_paused = data.get("is_paused")
        is_disabled = data.get("is_disabled")
        db.update_printer_config(
            name,
            role=role,
            is_paused=bool(is_paused) if is_paused is not None else None,
            is_disabled=bool(is_disabled) if is_disabled is not None else None,
        )
        printers = printer_manager.get_printers_with_live_status()
        return jsonify(
            {
                "printers": [p for p in printers if p["is_active"]],
                "all_printers": printers,
            }
        )

    # -----------------------------------------------------------------------
    # Admin Job Controls, Preview & Image Editing
    # -----------------------------------------------------------------------

    @app.post("/api/admin/jobs/<int:job_id>/update")
    @admin_required_api
    def api_admin_job_update(job_id: int):
        job = db.get_job_by_id(job_id)
        if not job:
            return jsonify({"error": "Job not found."}), 404
        if job["status"] not in ("Waiting for Approval", "Paused") or job.get("windows_job_id"):
            return jsonify({"error": f"Cannot edit options while job status is '{job['status']}'."}), 400

        data = request.get_json(silent=True) or {}

        selected_pages = None
        page_range_str = None
        page_range_skipped = None
        if "page_range_str" in data:
            try:
                selected_pages, page_range_str = file_processor.parse_page_range(
                    data.get("page_range_str"), job["total_pages"]
                )
                page_range_skipped = False
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400

        copies = data.get("copies")
        if copies is not None:
            try:
                copies = int(copies)
                if copies < 1 or copies > 500:
                    return jsonify({"error": "Copies must be between 1 and 500."}), 400
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid copies number."}), 400

        color_mode = data.get("color_mode")
        if color_mode is not None and color_mode not in ("bw", "color"):
            return jsonify({"error": "Invalid color mode."}), 400

        print_side = data.get("print_side")
        if print_side is not None and print_side not in ("single", "double"):
            return jsonify({"error": "Invalid print side."}), 400

        override_printer = data.get("override_printer")
        clear_override = False
        if override_printer is not None:
            override_printer = str(override_printer).strip()
            if override_printer == "":
                clear_override = True

        updated = db.update_job_options_and_reprice(
            job_id,
            color_mode=color_mode,
            print_side=print_side,
            copies=copies,
            page_range_str=page_range_str,
            selected_pages=selected_pages,
            page_range_skipped=page_range_skipped,
            override_printer=override_printer,
            clear_override_printer=clear_override,
        )
        return jsonify({"job": updated})

    @app.post("/api/admin/jobs/<int:job_id>/approve")
    @admin_required_api
    def api_admin_job_approve(job_id: int):
        job = db.get_job_by_id(job_id)
        if not job:
            return jsonify({"error": "Job not found."}), 404
        if job.get("upload_kind") == "photo":
            return jsonify(
                {"error": "Download this photo, prepare and print it manually, then mark the request done."}
            ), 400

        data = request.get_json(silent=True) or {}
        if data:
            if job["status"] not in ("Waiting for Approval", "Paused") or job.get("windows_job_id"):
                return jsonify({"error": f"Cannot edit or approve job in state '{job['status']}'."}), 400
            # Allow saving quick option adjustments inline right when approving
            try:
                selected_pages = None
                page_range_str = None
                page_range_skipped = None
                if "page_range_str" in data:
                    selected_pages, page_range_str = file_processor.parse_page_range(
                        data.get("page_range_str"), job["total_pages"]
                    )
                    page_range_skipped = False
                override_printer = data.get("override_printer")
                clear_override = override_printer is not None and str(override_printer).strip() == ""
                db.update_job_options_and_reprice(
                    job_id,
                    color_mode=data.get("color_mode"),
                    print_side=data.get("print_side"),
                    copies=int(data["copies"]) if data.get("copies") is not None else None,
                    page_range_str=page_range_str,
                    selected_pages=selected_pages,
                    page_range_skipped=page_range_skipped,
                    override_printer=(
                        str(override_printer).strip() if override_printer is not None else None
                    ),
                    clear_override_printer=clear_override,
                )
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400

        try:
            updated = printer_manager.dispatch_print_job_async(job_id)
            return jsonify({"job": updated})
        except printer_manager.PrinterRoutingError as exc:
            return jsonify({"error": str(exc)}), 400
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

    @app.post("/api/admin/jobs/<int:job_id>/reject")
    @admin_required_api
    def api_admin_job_reject(job_id: int):
        job = db.get_job_by_id(job_id)
        if not job:
            return jsonify({"error": "Job not found."}), 404
        data = request.get_json(silent=True) or {}
        reason = (data.get("reason") or "Rejected at counter by Admin").strip()[:200]
        updated = db.update_job_fields(
            job_id,
            {"status": JOB_STATUS_REJECTED, "status_note": reason},
        )
        return jsonify({"job": updated})

    @app.post("/api/admin/jobs/<int:job_id>/pause")
    @admin_required_api
    def api_admin_job_pause(job_id: int):
        updated = printer_manager.pause_job(job_id)
        if not updated:
            return jsonify({"error": "Job not found."}), 404
        return jsonify({"job": updated})

    @app.post("/api/admin/jobs/<int:job_id>/resume")
    @admin_required_api
    def api_admin_job_resume(job_id: int):
        try:
            updated = printer_manager.resume_job(job_id)
        except printer_manager.PrinterRoutingError as exc:
            return jsonify({"error": str(exc)}), 400
        if not updated:
            return jsonify({"error": "Job not found."}), 404
        return jsonify({"job": updated})

    @app.post("/api/admin/jobs/<int:job_id>/cancel")
    @admin_required_api
    def api_admin_job_cancel(job_id: int):
        updated = printer_manager.cancel_job(job_id)
        if not updated:
            return jsonify({"error": "Job not found."}), 404
        return jsonify({"job": updated})

    @app.post("/api/admin/jobs/<int:job_id>/complete")
    @admin_required_api
    def api_admin_job_complete(job_id: int):
        job = db.get_job_by_id(job_id)
        if not job:
            return jsonify({"error": "Job not found."}), 404
        if job.get("upload_kind") == "photo":
            return jsonify({"error": "Use Mark Done after preparing and printing this photo manually."}), 400
        if job["status"] == JOB_STATUS_COMPLETED:
            return jsonify({"job": job})
        if not job.get("assigned_printer"):
            # Fallback if admin manually forces completion from pause
            printer_name = job.get("override_printer") or printer_manager.preview_routed_printer(job) or "Manual Counter"
            db.update_job_fields(job_id, {"assigned_printer": printer_name})
        updated = printer_manager.finalize_job_completed(job_id, force=True)
        return jsonify({"job": updated})

    @app.get("/api/admin/jobs/<int:job_id>/photo-download")
    @admin_required_api
    def api_admin_photo_download(job_id: int):
        job = db.get_job_by_id(job_id)
        if not job or job.get("upload_kind") != "photo":
            abort(404)
        if job["file_status"] != "Available" or not Path(job["file_path"]).is_file():
            return jsonify({"error": "Photo file is no longer available on disk."}), 404
        return send_file(
            job["file_path"],
            as_attachment=True,
            download_name=job["original_filename"],
        )

    @app.post("/api/admin/jobs/<int:job_id>/photo-complete")
    @admin_required_api
    def api_admin_photo_complete(job_id: int):
        job = db.get_job_by_id(job_id)
        if not job or job.get("upload_kind") != "photo":
            return jsonify({"error": "Photo request not found."}), 404
        if job["status"] != "Waiting for Approval":
            return jsonify({"error": "Only waiting photo requests can be marked done."}), 400
        updated = db.complete_photo_job(job_id)
        if not updated or updated["status"] != "Completed":
            return jsonify({"error": "Photo request could not be completed."}), 409
        return jsonify({"job": updated})

    @app.post("/api/admin/jobs/<int:job_id>/move")
    @admin_required_api
    def api_admin_job_move(job_id: int):
        data = request.get_json(silent=True) or {}
        direction = (data.get("direction") or "").lower()
        if direction not in ("up", "down"):
            return jsonify({"error": "Direction must be 'up' or 'down'."}), 400
        moved = db.move_job_in_queue(job_id, direction)
        return jsonify({"moved": moved})

    @app.route("/api/admin/jobs/<int:job_id>", methods=["DELETE"])
    @app.post("/api/admin/jobs/<int:job_id>/delete")
    @admin_required_api
    def api_admin_job_delete(job_id: int):
        job = db.get_job_by_id(job_id)
        if not job:
            return jsonify({"error": "Job not found."}), 404

        data = request.get_json(silent=True) or {}
        mode = (request.args.get("mode") or data.get("mode") or "full").strip().lower()

        if job.get("assigned_printer") and job.get("windows_job_id"):
            printer_manager.control_windows_job(job["assigned_printer"], job["windows_job_id"], "cancel")

        file_processor.remove_file_safely(job.get("file_path"))
        file_processor.remove_file_safely(job.get("edited_file_path"))

        if mode == "file_only":
            updated = db.mark_job_file_manually_deleted(job_id)
            return jsonify({"deleted": "file_only", "job": updated})

        # Remove from queue view; Excel reports & print_logs remain permanently intact!
        db.delete_job_record(job_id)
        return jsonify({"deleted": "full", "job_id": job_id})

    @app.get("/api/admin/jobs/<int:job_id>/preview/pdf/<int:page_num>")
    @admin_required_api
    def api_admin_preview_pdf_page(job_id: int, page_num: int):
        job = db.get_job_by_id(job_id)
        if not job or job["file_type"] != "pdf":
            abort(404)
        if job["file_status"] != "Available" or not Path(job["file_path"]).is_file():
            return jsonify({"error": "File is no longer available on disk."}), 404

        dpi = min(220, max(72, int(request.args.get("dpi", 110))))
        try:
            png_bytes = file_processor.render_pdf_page_png(job["file_path"], page_num, dpi=dpi)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        resp = Response(png_bytes, mimetype="image/png")
        resp.headers["Cache-Control"] = "private, max-age=120"
        return resp

    @app.get("/api/admin/jobs/<int:job_id>/preview/image")
    @admin_required_api
    def api_admin_preview_image(job_id: int):
        job = db.get_job_by_id(job_id)
        if not job or job["file_type"] != "image":
            abort(404)
        if job["file_status"] != "Available":
            return jsonify({"error": "File is no longer available on disk."}), 404

        source = (request.args.get("source") or "current").strip()
        target_path = (
            job["file_path"]
            if source == "original" or not job.get("edited_file_path")
            else job["edited_file_path"]
        )
        if not Path(target_path).is_file():
            target_path = job["file_path"]
        if not Path(target_path).is_file():
            return jsonify({"error": "Image file not found on disk."}), 404

        png_bytes = file_processor.render_image_preview_png(target_path)
        resp = Response(png_bytes, mimetype="image/png")
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.post("/api/admin/jobs/<int:job_id>/image-edit")
    @admin_required_api
    def api_admin_image_edit(job_id: int):
        job = db.get_job_by_id(job_id)
        if not job or job["file_type"] != "image":
            return jsonify({"error": "Image job not found."}), 404
        if job["file_status"] != "Available" or not Path(job["file_path"]).is_file():
            return jsonify({"error": "Original image file is no longer on disk."}), 404

        data = request.get_json(silent=True) or {}
        if data.get("reset"):
            file_processor.remove_file_safely(job.get("edited_file_path"))
            updated = db.update_job_fields(
                job_id,
                {"edited_file_path": None, "edit_params_json": None},
            )
            return jsonify({"job": updated})

        rotate_deg = int(data.get("rotate_deg", 0)) % 360
        brightness = float(data.get("brightness", 1.0))
        contrast = float(data.get("contrast", 1.0))
        crop = data.get("crop")  # {x, y, w, h} normalized 0..1

        edited_name = f"edited_{job['job_uuid']}.png"
        edited_path = Path(job["file_path"]).parent / edited_name
        dims = file_processor.apply_image_edits(
            job["file_path"],
            edited_path,
            rotate_deg=rotate_deg,
            crop_norm=crop,
            brightness=brightness,
            contrast=contrast,
        )

        import json

        params = {
            "rotate_deg": rotate_deg,
            "crop": crop,
            "brightness": brightness,
            "contrast": contrast,
        }
        updated = db.update_job_fields(
            job_id,
            {
                "edited_file_path": str(edited_path),
                "edit_params_json": json.dumps(params),
            },
        )
        return jsonify({"job": updated, "dimensions": dims})

    # -----------------------------------------------------------------------
    # Rate Limit Reset, Settings, and Daily Excel Reports
    # -----------------------------------------------------------------------

    @app.post("/api/admin/rate-limit/reset")
    @admin_required_api
    def api_admin_reset_rate_limit():
        data = request.get_json(silent=True) or {}
        if data.get("all"):
            cleared = db.reset_all_rate_limits()
            return jsonify({"cleared": cleared})
        cleared = db.reset_rate_limit(
            client_ip=data.get("client_ip"),
            device_id=data.get("device_id"),
            job_id=data.get("job_id"),
        )
        return jsonify({"cleared": cleared})

    @app.post("/api/admin/settings")
    @admin_required_api
    def api_admin_update_settings():
        data = request.get_json(silent=True) or {}
        updates: dict[str, Any] = {}

        if "shop_name" in data:
            val = str(data["shop_name"]).strip()[:60]
            if val:
                updates["shop_name"] = val

        for key, min_v, max_v in (
            ("color_rate", 0.0, 1000.0),
            ("bw_rate", 0.0, 1000.0),
        ):
            if key in data:
                try:
                    num = float(data[key])
                    if num < min_v or num > max_v:
                        return jsonify({"error": f"{key} must be between {min_v} and {max_v}."}), 400
                    updates[key] = str(int(num) if num.is_integer() else round(num, 2))
                except (TypeError, ValueError):
                    return jsonify({"error": f"Invalid numeric value for {key}."}), 400

        if "cooldown_seconds" in data:
            try:
                sec = int(data["cooldown_seconds"])
                if sec < 0 or sec > 3600:
                    return jsonify({"error": "Cooldown seconds must be between 0 and 3600."}), 400
                updates["cooldown_seconds"] = str(sec)
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid cooldown seconds."}), 400

        if "auto_delete_minutes" in data:
            try:
                mins = int(data["auto_delete_minutes"])
                if mins < 1 or mins > 1440:
                    return jsonify({"error": "Auto-delete minutes must be between 1 and 1440."}), 400
                updates["auto_delete_minutes"] = str(mins)
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid auto-delete minutes."}), 400

        if "auto_delete_enabled" in data:
            if not isinstance(data["auto_delete_enabled"], bool):
                return jsonify({"error": "Auto-delete enabled must be true or false."}), 400
            updates["auto_delete_enabled"] = "1" if data["auto_delete_enabled"] else "0"

        if "upload_directory" in data:
            raw_directory = data["upload_directory"]
            if not isinstance(raw_directory, str) or not raw_directory.strip():
                return jsonify({"error": "Choose a valid upload directory."}), 400
            selected_directory = Path(raw_directory).expanduser()
            if not selected_directory.is_absolute():
                return jsonify({"error": "Upload directory must be an absolute Windows path."}), 400
            try:
                selected_directory.mkdir(parents=True, exist_ok=True)
                if not selected_directory.is_dir():
                    raise OSError("Selected path is not a directory.")
                with tempfile.NamedTemporaryFile(dir=selected_directory, prefix=".cc-write-check-"):
                    pass
                updates["upload_directory"] = str(selected_directory.resolve())
            except OSError as exc:
                return jsonify({"error": f"Upload directory is not writable: {exc}"}), 400

        if "preferred_ip" in data:
            updates["preferred_ip"] = str(data["preferred_ip"]).strip()

        if "allow_remote_admin" in data:
            updates["allow_remote_admin"] = "1" if data["allow_remote_admin"] else "0"

        if "start_with_windows" in data:
            from services.tray_app import set_startup_enabled

            enabled = bool(data["start_with_windows"])
            try:
                set_startup_enabled(enabled)
            except OSError as exc:
                return jsonify({"error": f"Could not update Windows startup setting: {exc}"}), 500
            updates["start_with_windows"] = "1" if enabled else "0"

        if "admin_pin" in data:
            pin = str(data["admin_pin"]).strip()
            if pin:
                updates["admin_pin"] = pin

        if updates:
            db.update_settings(updates)
        return jsonify({"saved": True})

    @app.post("/api/admin/select-upload-directory")
    @admin_required_api
    def api_admin_select_upload_directory():
        try:
            import tkinter as tk
            from tkinter import filedialog
        except ImportError as exc:
            return jsonify({"error": f"Windows folder picker is unavailable: {exc}"}), 500

        root = None
        try:
            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            selected = filedialog.askdirectory(
                parent=root,
                title="Choose Auto Print upload folder",
                initialdir=str(_configured_upload_directory()),
                mustexist=True,
            )
        except Exception as exc:
            return jsonify({"error": f"Could not open Windows folder picker: {exc}"}), 500
        finally:
            if root is not None:
                root.destroy()

        if not selected:
            return jsonify({"cancelled": True})
        return jsonify({"directory": str(Path(selected).resolve())})

    @app.post("/api/admin/shop-logo")
    @admin_required_api
    def api_admin_upload_shop_logo():
        upload = request.files.get("logo")
        if upload is None or not upload.filename:
            return jsonify({"error": "Choose a logo image first."}), 400
        image_bytes = upload.stream.read(5 * 1024 * 1024 + 1)
        if len(image_bytes) > 5 * 1024 * 1024:
            return jsonify({"error": "Logo image must be 5 MB or smaller."}), 400

        try:
            with Image.open(io.BytesIO(image_bytes)) as source:
                if source.format not in ("PNG", "JPEG", "WEBP"):
                    return jsonify({"error": "Logo must be a PNG, JPG, or WEBP image."}), 400
                if source.width * source.height > 25_000_000:
                    return jsonify({"error": "Logo image dimensions are too large."}), 400
                source.verify()
            with Image.open(io.BytesIO(image_bytes)) as source:
                logo = ImageOps.exif_transpose(source)
                logo.thumbnail((512, 512), Image.Resampling.LANCZOS)
                output = io.BytesIO()
                logo.convert("RGBA").save(output, format="PNG", optimize=True)
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
            return jsonify({"error": f"Invalid logo image: {exc}"}), 400

        temp_path = DATA_DIR / f".shop-logo-{secrets.token_hex(8)}.tmp"
        try:
            temp_path.write_bytes(output.getvalue())
            temp_path.replace(SHOP_LOGO_PATH)
        except OSError as exc:
            file_processor.remove_file_safely(str(temp_path))
            return jsonify({"error": f"Could not save shop logo: {exc}"}), 500
        return jsonify({"saved": True})

    @app.delete("/api/admin/shop-logo")
    @admin_required_api
    def api_admin_delete_shop_logo():
        try:
            SHOP_LOGO_PATH.unlink(missing_ok=True)
        except OSError as exc:
            return jsonify({"error": f"Could not remove shop logo: {exc}"}), 500
        return jsonify({"removed": True})

    @app.get("/api/admin/reports/today/download")
    @admin_required_api
    def api_admin_download_today_report():
        excel_logger.sync_pending_excel_logs()
        path = excel_logger.ensure_today_excel_exists()
        return send_file(
            str(path),
            as_attachment=True,
            download_name=path.name,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    @app.get("/api/admin/reports/download/<filename>")
    @admin_required_api
    def api_admin_download_report(filename: str):
        safe_name = Path(filename).name
        if not safe_name.endswith("_City_Computer_Print_Log.xlsx"):
            abort(404)
        target = REPORTS_DIR / safe_name
        if not target.is_file():
            abort(404)
        return send_file(
            str(target),
            as_attachment=True,
            download_name=safe_name,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    return app


def run_server() -> None:
    logging.basicConfig(
        level=logging.INFO,
        handlers=[
            RotatingFileHandler(
                REPORTS_DIR / "server.log",
                maxBytes=1_000_000,
                backupCount=3,
                encoding="utf-8",
            )
        ],
    )
    port = int(os.environ.get("CITY_COMPUTER_PORT", DEFAULT_PORT))
    host = os.environ.get("CITY_COMPUTER_HOST", DEFAULT_HOST)
    app = create_app(port=port)

    net = network_utils.get_shop_network_info(
        port=port,
        preferred_ip=db.get_setting("preferred_ip", ""),
    )
    print("=" * 64)
    print("  Auto Print - Local Wi-Fi Print Queue Server")
    print("=" * 64)
    print(f"  PC Admin Panel : http://127.0.0.1:{port}/admin")
    print(f"  Customer Wi-Fi : {net['local_url']}")
    print(f"  All LAN IPs    : {', '.join(net['available_ips'])}")
    print("=" * 64)

    try:
        from waitress.server import create_server

        server = create_server(
            app,
            host=host,
            port=port,
            threads=12,
            max_request_body_size=1024**4,
            channel_timeout=3600,
        )
        if os.name == "nt":
            from services.tray_app import run_tray

            try:
                run_tray(server, port)
            except Exception:
                logging.getLogger("city_computer").exception(
                    "Could not start the system tray; keeping the print server running."
                )
                server.run()
        else:
            server.run()
    except ImportError:
        app.run(host=host, port=port, threaded=True, use_reloader=False)


if __name__ == "__main__":
    run_server()
