# Auto Print — Local Wi-Fi Print Queue & Shop Management

A fast, lightweight, Windows-ready Wi-Fi print shop server built with **Python (Flask)**, **SQLite**, **openpyxl**, **PyMuPDF**, **Pillow**, **qrcode**, and **pywin32**.

Customers on your shop's Wi-Fi scan the QR code (or open the local IP URL) from any mobile browser—even older low-end Android phones—follow a short wizard, get a Token ID (e.g. `#101`), and wait for counter approval. Nothing prints until you collect payment and click **Approve & Print** in the PC Admin Panel.

Customers can select multiple Word (DOC/DOCX), PDF, and image files in one request. Word files are converted to PDF using Microsoft Word installed on the print server; the files are combined into a single print job. Excel workbooks are not accepted as customer print uploads.

The admin can optionally upload a PNG, JPG, or WEBP shop logo in **Settings & Rates**. It appears in the customer and admin headers.

New submitted print-job files are stored by default in `%USERPROFILE%\Documents\City Computer\Uploads`. The admin can select another folder in **Settings & Rates**. Auto-delete is enabled by default (60 minutes); disabling it keeps submitted job files until the admin deletes the job. Unsubmitted staging uploads continue to expire after 30 minutes.

Customers can also submit a single picture as a **Passport Size**, **Stamp Size**, or **Other / Tell the Admin** request, then choose a photo print package: **2 copies for 30 BDT** or **4 copies for 40 BDT**. The selected quantity and fixed price appear in the customer summary/status and admin queue. The original image is saved in `%USERPROFILE%\Documents\Auto Print\Photo Orders`. Photo requests appear in the admin queue and trigger a dashboard and Windows notification. The admin downloads the original, decides the dimensions and page layout, prepares and prints it manually, then marks the request done. The app does not resize, arrange, or send photo requests to a printer automatically. The normal uploaded-file auto-delete setting also applies to photo requests.

---

## Folder Structure

```text
City Computer/
├── app.py                      # Flask web server & API routes
├── config.py                   # Paths, defaults, statuses, allowed formats
├── requirements.txt            # Python package dependencies
├── start_city_computer.bat     # Double-click Windows launcher
├── CityComputer.spec           # PyInstaller build configuration
├── CityComputer.iss            # Inno Setup installer recipe
├── README.md                   # Setup and operation guide
├── city_computer.db            # SQLite database (auto-created on first run)
├── uploads/                    # Uploaded files (auto-deleted 1 hour after upload)
├── reports/                    # Daily Excel logs in development; packaged data is in Local AppData
├── services/
│   ├── database.py             # SQLite schema, pricing, token IDs, rate limit & logs
│   ├── file_processor.py       # PDF/Image page detection, page ranges, Pillow image editor
│   ├── printer_manager.py      # Windows printer auto-detection, smart routing & GDI printing
│   ├── excel_logger.py         # Daily persistent .xlsx report writer
│   ├── network_utils.py        # LAN Wi-Fi IP detection & QR code generator
│   ├── background_workers.py   # 1-hour auto-cleanup & Windows spooler monitor
│   └── tray_app.py             # Windows tray, request notifications & sign-in startup
├── static/
│   ├── css/mobile.css          # Ultra-light mobile wizard styles
│   ├── css/admin.css           # PC Admin dashboard styles
│   ├── js/mobile.js            # Customer 6-step wizard, cooldown timer & polling
│   └── js/admin.js             # Live queue controls, PDF selector & image editor canvas
└── templates/
    ├── mobile.html             # Customer mobile interface
    ├── admin.html              # PC Admin Panel
    └── admin_login.html        # Optional PIN gate for remote admin access
```

---

## Step-by-Step Windows Setup Instructions

### 1. Install Python on Windows
1. Download **Python 3.11 or 3.12 (64-bit)** from <https://www.python.org/downloads/windows/>.
2. During installation, **check the box "Add python.exe to PATH"** at the bottom of the installer, then click **Install Now**.

### 2. Create a Virtual Environment & Install Dependencies
Open **Command Prompt** or **PowerShell** inside the `City Computer` folder:

```powershell
cd "e:\Projects\City Computer"
python -m venv .venv
.venv\Scripts\activate
pip install --upgrade pip
pip install -r requirements.txt
```

> **Note:** On Windows, `pywin32` installs automatically via `requirements.txt`. If you ever see a `win32print` DLL error, run `.venv\Scripts\python.exe .venv\Scripts\pywin32_postinstall.py -install` in an elevated prompt.

### 3. Allow Port 5000 in Windows Firewall (Important for Mobile Wi-Fi Access)
So customers' phones on the shop Wi-Fi can reach your Windows PC:
1. Open **Windows Defender Firewall with Advanced Security** (or run PowerShell as Administrator):
   ```powershell
   New-NetFirewallRule -DisplayName "Auto Print Print Server" -Direction Inbound -Protocol TCP -LocalPort 5000 -Action Allow -Profile Private
   ```
2. Make sure your Windows Wi-Fi network profile is set to **Private** (Settings → Network & internet → Wi-Fi → Properties → Private network).

### 4. Run Auto Print
Double-click **`start_city_computer.bat`**. The server runs in the background with an Auto Print icon in the Windows system tray; click the icon to open the Admin Panel or right-click it to exit.

- Enable **Start Auto Print when I sign in to Windows** in **Settings & Rates** to start it automatically for the current Windows user. The user must be signed in, and the PC must remain on.
- New print requests show a Windows tray notification. Notifications require the tray app to be running.

- **PC Admin Panel:** Opens automatically at `http://127.0.0.1:5000/admin`
- **Customer Wi-Fi URL:** Displayed with a scannable QR code on the Admin Panel (e.g., `http://192.168.1.50:5000`). Use the **Print QR Poster** button to print and tape it to your shop counter!
- Printing Word documents requires Microsoft Word to be installed on the print server.

---

## Printer Configuration & Smart Routing

1. Install your Windows printer drivers normally in Windows **Printers & scanners** (e.g., 1 Color printer + 2 Black & White printers).
2. In the Admin Panel, open **Settings & Rates** → **Manage Printers** and click **Detect Printers** (also runs automatically at startup).
3. Assign each printer's role:
   - **Color Printer** — receives all Color print jobs.
   - **B&W Printer** — assign to 1, 2, or more Black & White printers.
   - Only assigned, online, enabled, and unpaused printers are shown on the dashboard. All detected printers remain available in **Manage Printers** for role, pause, and enable controls.
4. **How B&W Smart Routing works:**
   - Every B&W print job checks all active (non-paused, non-disabled, online) B&W printers and automatically routes to the **Least Busy** printer (fewest active/queued print jobs in Windows Spooler).
   - If you click **Pause** or **Disable** on one B&W printer (or it goes offline/out of paper), jobs automatically route to the remaining active B&W printer.
5. After **Approve & Print**, the app automatically selects the target printer and opens that printer's Windows driver settings before sending the job. Confirm or adjust duplex and other driver options, then choose **OK** to print. Cancelling the dialog leaves the job paused without printing. Duplex capability must be enabled in the installed Windows printer driver.

---

## Pricing & Daily Excel Logs

- **Sheet-Based Pricing:**
  - Single-Sided (এক পিঠ): `sheets_per_copy = selected_pages`
  - Double-Sided (দুই পিঠ): `sheets_per_copy = ceil(selected_pages / 2)`
  - Total Cost: `sheets_per_copy * copies * rate_per_sheet`
- **Default Rates:** `5 BDT` per Color sheet, `2 BDT` per B&W sheet (editable anytime in **Settings & Rates**).
- **Daily Excel Reports:** Stored permanently in `reports/YYYY-MM-DD_City_Computer_Print_Log.xlsx`.
  - Submitted customer files use the admin-selected folder (default: `%USERPROFILE%\Documents\City Computer\Uploads`) and are automatically deleted after **1 hour** when auto-delete is enabled; admins can also delete a job's file manually.
  - The packaged app stores its database and reports in `%LOCALAPPDATA%\City Computer` so it can run as a normal signed-in Windows user. On upgrade, legacy data from the old packaged folder is copied forward without deleting the original.

After running `AutoPrint_Setup.exe`, the app is installed under Program Files and can be launched from the Start Menu as **Auto Print**. The setup file can then be deleted; uninstalling the app later does not delete the database, reports, or customer uploads.

## Rebuild the Windows Installer

From the project directory with dependencies installed:

```powershell
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm CityComputer.spec
```

Then compile `CityComputer.iss` with Inno Setup 6. The installer uses the existing AppId and install/data paths so it upgrades the current installation without moving existing settings or files.

---

## Security Note

- By default, `/admin` is only accessible directly from the shop Windows PC (`127.0.0.1` / `localhost`), so customers on the shop Wi-Fi cannot open `/admin` from their phones.
- If you want to manage the queue from a shop tablet or phone on Wi-Fi, enable **Allow Remote Admin Panel Access via PIN** and set an **Admin PIN** in **Settings & Rates**.
