import os
import sys
import re
import shlex
import time
import json
import shutil
import datetime
import subprocess
import gc
import traceback
import copy
import hashlib

# ==============================================================================
# 0. DIRECTORY INITIALIZATION
# ==============================================================================
SOURCE_FOLDER = os.getcwd()
DIRS = {
    "input": os.path.join(SOURCE_FOLDER, "Local_Files"),
    "temp": os.path.join(SOURCE_FOLDER, "temp_work"),
    "output": os.path.join(SOURCE_FOLDER, "Processed_Stacks"),
    "conf_root": os.path.join(SOURCE_FOLDER, "studystack_configs"),
    "global": os.path.join(SOURCE_FOLDER, "studystack_configs", "global"),
    "sessions": os.path.join(SOURCE_FOLDER, "studystack_configs", "sessions"),
    "canvas": os.path.join(SOURCE_FOLDER, "Local_Files", "Canvas_Dump"),
}

for d in DIRS.values():
    os.makedirs(d, exist_ok=True)

# ==============================================================================
# 1. DEPENDENCY LOADER
# ==============================================================================
MISSING_DEPS = []

try:
    import fitz  # PyMuPDF
except ImportError:
    fitz = None
    MISSING_DEPS.append("pymupdf")

try:
    import requests
except ImportError:
    requests = None
    MISSING_DEPS.append("requests")

try:
    from PIL import Image
except ImportError:
    Image = None
    MISSING_DEPS.append("pillow")

try:
    import pytesseract
except ImportError:
    pytesseract = None
    MISSING_DEPS.append("pytesseract")

try:
    from pdf2image import convert_from_path
except ImportError:
    convert_from_path = None
    MISSING_DEPS.append("pdf2image")

try:
    import pdfkit
except ImportError:
    pdfkit = None

# ==============================================================================
# 2. DEFAULTS & PATHS
# ==============================================================================
PATH_CONFIG_FILE = os.path.join(DIRS["conf_root"], "dependency_paths.json")
CANVAS_CRED_FILE = os.path.join(DIRS["conf_root"], "canvas_credentials.json")

DEFAULT_PATHS = {
    "POPPLER": r"C:\\Program Files\\poppler\\poppler-25.12.0\\Library\\bin",
    "TESSERACT": r"C:\\Program Files\\Tesseract-OCR\\tesseract.exe",
    "LIBREOFFICE": r"C:\\Program Files\\LibreOffice\\program\\soffice.exe",
    "WKHTMLTOPDF": r"C:\\Program Files\\wkhtmltopdf\\bin\\wkhtmltopdf.exe",
}

DEFAULT_SETTINGS = {
    "SPLIT_FILES": True,
    "KEEP_MASTER_FILE": True,
    "ENABLE_INTERACTIVE_MODE": True,
    "HARD_LIMIT_MB": 95.0,
    "HARD_LIMIT_PAGES": 100,
    "LOGIC_MODE": "OR",
    "COMPRESSION_QUALITY": 85,
    "OCR_ENABLED": False,
    "OCR_LANGUAGE": "eng",
    "OCR_DPI": 300,
    "OCR_FORCE_IMAGES": False,
    "SAVED_SESSION": {},
}

SETTINGS = {}
PATHS = {}
WKHTMLTOPDF_CONFIG = None
PDF_MODE_ACTIVE = False

# ==============================================================================
# 3. CORE UTILITIES
# ==============================================================================

def clear_screen():
    os.system("cls" if os.name == "nt" else "clear")


def set_status(action, detail):
    timestamp = datetime.datetime.now().strftime("%H:%M:%S")
    msg = f"[{timestamp}] [{action:<12}] {detail[:65]}"
    sys.stdout.write(f"\r{msg:<100}")
    sys.stdout.flush()


def sanitize_filename(name):
    if not name:
        return "unnamed_item"
    return "".join(c for c in str(name) if c.isalnum() or c in " _-.").strip() or "unnamed_item"


def natural_sort_key(filename):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", filename)]


def stable_input_sort(file_names):
    return sorted(
        file_names,
        key=lambda f: (
            os.path.splitext(f)[1].lower(),
            natural_sort_key(os.path.splitext(f)[0]),
            f.lower(),
        ),
    )


def sha1_for_file(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()[:10]


def get_poppler_path_if_valid():
    poppler = PATHS.get("POPPLER", "")
    return poppler if poppler and os.path.exists(poppler) else None


def require_modules(*module_names):
    lookup = {
        "fitz": fitz,
        "requests": requests,
        "Image": Image,
        "pytesseract": pytesseract,
        "convert_from_path": convert_from_path,
    }
    missing = [m for m in module_names if lookup.get(m) is None]
    if missing:
        raise RuntimeError(
            "Missing required dependencies for this feature: "
            + ", ".join(missing)
            + ". Install: pip install pymupdf requests pytesseract pdf2image pillow"
        )


# ==============================================================================
# 4. CANVAS RAIDER MODULE
# ==============================================================================

def fetch_paginated(session, url):
    results = []
    curr_url = url + ("&" if "?" in url else "?") + "per_page=100"
    while curr_url:
        try:
            r = session.get(curr_url, timeout=15)
            if r.status_code != 200:
                break
            data = r.json()
            if isinstance(data, list):
                results.extend(data)
            else:
                results.append(data)
                break
            curr_url = r.links.get("next", {}).get("url")
        except Exception:
            break
    return results


def run_canvas_raider():
    require_modules("requests")
    cfg = {"API_URL": "", "SESSION_COOKIE": ""}
    if os.path.exists(CANVAS_CRED_FILE):
        with open(CANVAS_CRED_FILE) as f:
            cfg.update(json.load(f))

    while not cfg["API_URL"]:
        u = input("Canvas URL (e.g. utexas.instructure.com): ").strip()
        if u:
            cfg["API_URL"] = "https://" + u.replace("https://", "").rstrip("/")

    sess = requests.Session()
    if cfg["SESSION_COOKIE"]:
        sess.cookies.set("canvas_session", cfg["SESSION_COOKIE"])

    # Auth Check
    test = sess.get(f"{cfg['API_URL']}/api/v1/users/self")
    if test.status_code != 200:
        print("Login Required. [1] API Token [2] Session Cookie")
        choice = input("> ")
        if choice == "1":
            sess.headers.update({"Authorization": f"Bearer {input('Token: ')}"})
        else:
            cfg["SESSION_COOKIE"] = input("Cookie: ")
            sess.cookies.set("canvas_session", cfg["SESSION_COOKIE"])
        with open(CANVAS_CRED_FILE, "w") as f:
            json.dump(cfg, f)

    courses = fetch_paginated(sess, f"{cfg['API_URL']}/api/v1/courses?enrollment_state=active")
    clear_screen()
    print("--- CANVAS COURSES ---")
    for i, c in enumerate(courses, 1):
        print(f" [{i}] {c.get('name')}")

    sel = input("\nCourse # > ")
    if sel.isdigit() and 1 <= int(sel) <= len(courses):
        course = courses[int(sel) - 1]
        print(f"Raid initiated for {course.get('course_code')}...")
        # (Full recursive download logic would go here)
        time.sleep(2)


# ==============================================================================
# 5. FILE PROCESSING + OCR ENGINE
# ==============================================================================

def convert_docx_to_pdf(input_path):
    if not os.path.exists(PATHS["LIBREOFFICE"]):
        raise RuntimeError("LibreOffice path invalid. Fix in PATH CONFIG.")

    out_dir = DIRS["temp"]
    cmd = [
        PATHS["LIBREOFFICE"],
        "--headless",
        "--convert-to",
        "pdf",
        "--outdir",
        out_dir,
        input_path,
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    pdf_path = os.path.join(out_dir, os.path.splitext(os.path.basename(input_path))[0] + ".pdf")
    if not os.path.exists(pdf_path):
        raise RuntimeError("DOCX conversion failed.")
    return pdf_path


def image_to_searchable_pdf(image_path, out_pdf):
    require_modules("Image", "pytesseract")
    img = Image.open(image_path)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")

    pdf_bytes = pytesseract.image_to_pdf_or_hocr(
        img,
        extension="pdf",
        lang=SETTINGS["OCR_LANGUAGE"],
        config=f"--dpi {int(SETTINGS['OCR_DPI'])}",
    )
    with open(out_pdf, "wb") as f:
        f.write(pdf_bytes)


def pdf_to_searchable_pdf(input_pdf, out_pdf):
    require_modules("fitz", "convert_from_path", "pytesseract")
    poppler_path = get_poppler_path_if_valid()
    pages = convert_from_path(
        input_pdf,
        dpi=int(SETTINGS["OCR_DPI"]),
        fmt="png",
        poppler_path=poppler_path,
    )

    ocr_chunks = []
    total = len(pages)
    for idx, page in enumerate(pages, 1):
        set_status("OCR", f"Page {idx}/{total} -> {os.path.basename(input_pdf)}")
        chunk = pytesseract.image_to_pdf_or_hocr(
            page,
            extension="pdf",
            lang=SETTINGS["OCR_LANGUAGE"],
            config=f"--dpi {int(SETTINGS['OCR_DPI'])}",
        )
        ocr_chunks.append(chunk)

    out_doc = fitz.open()
    for chunk in ocr_chunks:
        tmp = fitz.open("pdf", chunk)
        out_doc.insert_pdf(tmp)
        tmp.close()

    out_doc.save(out_pdf, deflate=True, garbage=4)
    out_doc.close()


def needs_ocr_on_pdf(input_pdf):
    require_modules("fitz")
    if SETTINGS["OCR_FORCE_IMAGES"]:
        return True

    try:
        with fitz.open(input_pdf) as doc:
            sample = min(5, len(doc))
            for i in range(sample):
                if doc[i].get_text("text").strip():
                    return False
        return True
    except Exception:
        return True


def process_one_file(file_name):
    src = os.path.join(DIRS["input"], file_name)
    if not os.path.exists(src):
        return None

    base_name = sanitize_filename(os.path.splitext(file_name)[0])
    ext = os.path.splitext(file_name)[1].lower()
    out_name = f"{base_name}_{sha1_for_file(src)}.pdf"
    out_pdf = os.path.join(DIRS["output"], out_name)

    if ext == ".pdf":
        if SETTINGS["OCR_ENABLED"] and needs_ocr_on_pdf(src):
            pdf_to_searchable_pdf(src, out_pdf)
        else:
            shutil.copy2(src, out_pdf)
    elif ext in (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"):
        require_modules("Image")
        if SETTINGS["OCR_ENABLED"]:
            image_to_searchable_pdf(src, out_pdf)
        else:
            img = Image.open(src)
            if img.mode == "RGBA":
                img = img.convert("RGB")
            img.save(out_pdf, "PDF", resolution=float(SETTINGS["OCR_DPI"]))
    elif ext == ".docx":
        tmp_pdf = convert_docx_to_pdf(src)
        if SETTINGS["OCR_ENABLED"] and needs_ocr_on_pdf(tmp_pdf):
            pdf_to_searchable_pdf(tmp_pdf, out_pdf)
        else:
            shutil.copy2(tmp_pdf, out_pdf)
    else:
        return None

    return out_pdf


def run_processing_engine():
    allowed = [".pdf", ".png", ".jpg", ".jpeg", ".docx", ".tif", ".tiff", ".bmp", ".webp"]
    files = [f for f in os.listdir(DIRS["input"]) if os.path.splitext(f)[1].lower() in allowed]
    files = stable_input_sort(files)

    if not files:
        print("No supported files detected in Local_Files.")
        input("Press Enter to continue...")
        return

    print(f"Processing {len(files)} file(s)...")
    output_paths = []

    for idx, f in enumerate(files, 1):
        try:
            set_status("PROCESS", f"[{idx}/{len(files)}] {f}")
            out = process_one_file(f)
            if out:
                output_paths.append(out)
        except Exception as e:
            print(f"\nSkipped {f}: {e}")
        finally:
            gc.collect()

    print("\nDone.")
    print(f"Generated {len(output_paths)} output PDF(s) in: {DIRS['output']}")
    input("Press Enter to continue...")


# ==============================================================================
# 6. DASHBOARD & CONFIGS
# ==============================================================================

def load_configs():
    global SETTINGS, PATHS, WKHTMLTOPDF_CONFIG, PDF_MODE_ACTIVE
    SETTINGS = copy.deepcopy(DEFAULT_SETTINGS)
    PATHS = copy.deepcopy(DEFAULT_PATHS)

    if os.path.exists(PATH_CONFIG_FILE):
        with open(PATH_CONFIG_FILE, "r") as f:
            PATHS.update(json.load(f))

    g_files = sorted([f for f in os.listdir(DIRS["global"]) if f.endswith(".json")])
    if g_files:
        with open(os.path.join(DIRS["global"], g_files[-1]), "r") as f:
            SETTINGS.update(json.load(f))

    # Apply Path Environment
    if pytesseract and os.path.exists(PATHS["TESSERACT"]):
        pytesseract.pytesseract.tesseract_cmd = PATHS["TESSERACT"]
    if os.path.exists(PATHS["POPPLER"]):
        if PATHS["POPPLER"] not in os.environ["PATH"]:
            os.environ["PATH"] += os.pathsep + PATHS["POPPLER"]

    if os.path.exists(PATHS["WKHTMLTOPDF"]) and pdfkit:
        try:
            WKHTMLTOPDF_CONFIG = pdfkit.configuration(wkhtmltopdf=PATHS["WKHTMLTOPDF"])
            PDF_MODE_ACTIVE = True
        except Exception:
            pass


def save_global_config():
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    p = os.path.join(DIRS["global"], f"settings_{ts}.json")
    with open(p, "w") as f:
        json.dump(SETTINGS, f, indent=4)


def run_path_menu():
    global PATHS
    while True:
        clear_screen()
        print("--- PATH CONFIG ---")
        keys = list(PATHS.keys())
        for i, k in enumerate(keys, 1):
            exists = "✓" if os.path.exists(PATHS[k]) else "X"
            print(f" [{i}] {k:<12} [{exists}] {PATHS[k]}")
        cmd = input("\nCMD: # <new_path> or Enter to return > ").strip()
        if not cmd:
            break
        if " " in cmd:
            idx = int(cmd.split()[0]) - 1
            PATHS[keys[idx]] = cmd.split(" ", 1)[1].strip().strip('"')
            with open(PATH_CONFIG_FILE, "w") as f:
                json.dump(PATHS, f, indent=4)
            load_configs()


def run_ocr_settings_menu():
    while True:
        clear_screen()
        print("--- OCR SETTINGS ---")
        print(f" [1] OCR Enabled         : {SETTINGS['OCR_ENABLED']}")
        print(f" [2] OCR Language        : {SETTINGS['OCR_LANGUAGE']}")
        print(f" [3] OCR DPI             : {SETTINGS['OCR_DPI']}")
        print(f" [4] Force OCR on PDFs   : {SETTINGS['OCR_FORCE_IMAGES']}")
        print("\nCMD: number to edit/toggle, Enter to return")
        c = input("> ").strip()
        if not c:
            return
        if c == "1":
            SETTINGS["OCR_ENABLED"] = not SETTINGS["OCR_ENABLED"]
        elif c == "2":
            val = input("Language (e.g., eng or eng+spa): ").strip()
            if val:
                SETTINGS["OCR_LANGUAGE"] = val
        elif c == "3":
            val = input("DPI (150-600): ").strip()
            if val.isdigit() and 150 <= int(val) <= 600:
                SETTINGS["OCR_DPI"] = int(val)
        elif c == "4":
            SETTINGS["OCR_FORCE_IMAGES"] = not SETTINGS["OCR_FORCE_IMAGES"]


def app_main():
    load_configs()
    while True:
        clear_screen()
        if MISSING_DEPS:
            print("WARNING: Some optional dependencies are missing:")
            print(" - " + ", ".join(sorted(set(MISSING_DEPS))))
            print("   OCR/Canvas features may be unavailable until installed.")
            print("-" * 35)
        try:
            files = [
                f
                for f in os.listdir(DIRS["input"])
                if os.path.splitext(f)[1].lower() in [".pdf", ".png", ".jpg", ".jpeg", ".docx", ".tif", ".tiff", ".bmp", ".webp"]
            ]
            files = stable_input_sort(files)
        except Exception:
            files = []

        print("=== STUDYSTACK DASHBOARD ===")
        print(" [0] Canvas Raider")
        print("-" * 35)
        print(f" [1] Source Files    : {len(files)} detected")
        print(f" [2] Split Files     : {SETTINGS['SPLIT_FILES']}")
        print(f" [3] Keep Master     : {SETTINGS['KEEP_MASTER_FILE']}")
        print(f" [4] Review Mode     : {SETTINGS['ENABLE_INTERACTIVE_MODE']}")
        print(f" [5] OCR Mode        : {SETTINGS['OCR_ENABLED']}")
        print(f" [6] Logic Setup     : {SETTINGS['LOGIC_MODE']} (<{SETTINGS['HARD_LIMIT_MB']}MB)")
        print(" [7] Config Manager  : Save Current Settings")
        print(" [8] PATH CONFIG     : Fix Poppler/Tesseract")
        print(" [9] OCR SETTINGS    : Language / DPI / Force")
        print("\n  Enter = START PROCESSING  |  Q = Quit")

        c = input("\nINIT > ").strip().lower()
        if c == "q":
            break
        if c == "0":
            run_canvas_raider()
        elif c == "8":
            run_path_menu()
        elif c == "9":
            run_ocr_settings_menu()
        elif c in ["2", "3", "4", "5"]:
            key = {
                "2": "SPLIT_FILES",
                "3": "KEEP_MASTER_FILE",
                "4": "ENABLE_INTERACTIVE_MODE",
                "5": "OCR_ENABLED",
            }[c]
            SETTINGS[key] = not SETTINGS[key]
        elif c == "7":
            save_global_config()
            print("Config saved.")
            time.sleep(0.8)
        elif c == "":
            print("\nInitializing processing engine...")
            time.sleep(0.7)
            run_processing_engine()


if __name__ == "__main__":
    try:
        app_main()
    except Exception:
        with open("CRASH_LOG.txt", "w") as f:
            traceback.print_exc(file=f)
        print("CRITICAL ERROR. Check 'CRASH_LOG.txt'.")
        input("Press Enter to close...")
