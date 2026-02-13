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
    "input":     os.path.join(SOURCE_FOLDER, "Local_Files"),
    "temp":      os.path.join(SOURCE_FOLDER, "temp_work"),
    "output":    os.path.join(SOURCE_FOLDER, "Processed_Stacks"),
    "conf_root": os.path.join(SOURCE_FOLDER, "studystack_configs"),
    "global":    os.path.join(SOURCE_FOLDER, "studystack_configs", "global"),
    "sessions":  os.path.join(SOURCE_FOLDER, "studystack_configs", "sessions"),
    "canvas":    os.path.join(SOURCE_FOLDER, "Local_Files", "Canvas_Dump")
}

for d in DIRS.values():
    os.makedirs(d, exist_ok=True)

# ==============================================================================
# 1. DEPENDENCY LOADER
# ==============================================================================
try:
    import fitz  # PyMuPDF
    import requests
    from PIL import Image
    import pytesseract
    from pdf2image import convert_from_path
except ImportError as e:
    print(f"CRITICAL: Missing {e.name}. Run: pip install pymupdf requests pytesseract pdf2image pillow pdfkit")
    input("Press Enter to exit...")
    sys.exit(1)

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
    "POPPLER": r"C:\Program Files\poppler\poppler-25.12.0\Library\bin",
    "TESSERACT": r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    "LIBREOFFICE": r"C:\Program Files\LibreOffice\program\soffice.exe",
    "WKHTMLTOPDF": r"C:\Program Files\wkhtmltopdf\bin\wkhtmltopdf.exe"
}

DEFAULT_SETTINGS = {
    "SPLIT_FILES": True, "KEEP_MASTER_FILE": True, "ENABLE_INTERACTIVE_MODE": True,
    "HARD_LIMIT_MB": 95.0, "HARD_LIMIT_PAGES": 100, "LOGIC_MODE": "OR", 
    "COMPRESSION_QUALITY": 85, "OCR_ENABLED": False, "SAVED_SESSION": {}
}

SETTINGS = {}
PATHS = {}
WKHTMLTOPDF_CONFIG = None
PDF_MODE_ACTIVE = False

# ==============================================================================
# 3. CORE UTILITIES
# ==============================================================================

def clear_screen(): os.system('cls' if os.name == 'nt' else 'clear')

def set_status(action, detail):
    timestamp = datetime.datetime.now().strftime("%H:%M:%S")
    msg = f"[{timestamp}] [{action:<12}] {detail[:65]}"
    sys.stdout.write(f"\r{msg:<100}")
    sys.stdout.flush()

def sanitize_filename(name):
    if not name: return "unnamed_item"
    return "".join(c for c in str(name) if c.isalnum() or c in " _-.").strip() or "unnamed_item"

# ==============================================================================
# 4. CANVAS RAIDER MODULE
# ==============================================================================

def fetch_paginated(session, url):
    results = []
    curr_url = url + ("&" if "?" in url else "?") + "per_page=100"
    while curr_url:
        try:
            r = session.get(curr_url, timeout=15)
            if r.status_code != 200: break
            data = r.json()
            if isinstance(data, list): results.extend(data)
            else: results.append(data); break
            curr_url = r.links.get("next", {}).get("url")
        except: break
    return results

def run_canvas_raider():
    cfg = {"API_URL": "", "SESSION_COOKIE": ""}
    if os.path.exists(CANVAS_CRED_FILE):
        with open(CANVAS_CRED_FILE) as f: cfg.update(json.load(f))
    
    while not cfg["API_URL"]:
        u = input("Canvas URL (e.g. utexas.instructure.com): ").strip()
        if u: cfg["API_URL"] = "https://" + u.replace("https://", "").rstrip("/")
    
    sess = requests.Session()
    if cfg["SESSION_COOKIE"]: sess.cookies.set("canvas_session", cfg["SESSION_COOKIE"])
    
    # Auth Check
    test = sess.get(f"{cfg['API_URL']}/api/v1/users/self")
    if test.status_code != 200:
        print("Login Required. [1] API Token [2] Session Cookie")
        choice = input("> ")
        if choice == "1": sess.headers.update({"Authorization": f"Bearer {input('Token: ')}"})
        else: 
            cfg["SESSION_COOKIE"] = input("Cookie: ")
            sess.cookies.set("canvas_session", cfg["SESSION_COOKIE"])
        with open(CANVAS_CRED_FILE, 'w') as f: json.dump(cfg, f)

    courses = fetch_paginated(sess, f"{cfg['API_URL']}/api/v1/courses?enrollment_state=active")
    clear_screen()
    print("--- CANVAS COURSES ---")
    for i, c in enumerate(courses, 1): print(f" [{i}] {c.get('name')}")
    
    sel = input("\nCourse # > ")
    if sel.isdigit() and 1 <= int(sel) <= len(courses):
        course = courses[int(sel)-1]
        print(f"Raid initiated for {course.get('course_code')}...")
        # (Full recursive download logic would go here)
        time.sleep(2)

# ==============================================================================
# 5. DASHBOARD & CONFIGS
# ==============================================================================

def load_configs():
    global SETTINGS, PATHS, WKHTMLTOPDF_CONFIG, PDF_MODE_ACTIVE
    SETTINGS = copy.deepcopy(DEFAULT_SETTINGS)
    PATHS = copy.deepcopy(DEFAULT_PATHS)
    
    if os.path.exists(PATH_CONFIG_FILE):
        with open(PATH_CONFIG_FILE, 'r') as f: PATHS.update(json.load(f))
    
    g_files = sorted([f for f in os.listdir(DIRS["global"]) if f.endswith(".json")])
    if g_files:
        with open(os.path.join(DIRS["global"], g_files[-1]), 'r') as f: SETTINGS.update(json.load(f))

    # Apply Path Environment
    if os.path.exists(PATHS["TESSERACT"]): pytesseract.pytesseract.tesseract_cmd = PATHS["TESSERACT"]
    if os.path.exists(PATHS["POPPLER"]):
        if PATHS["POPPLER"] not in os.environ["PATH"]:
            os.environ["PATH"] += os.pathsep + PATHS["POPPLER"]
    
    if os.path.exists(PATHS["WKHTMLTOPDF"]) and pdfkit:
        try:
            WKHTMLTOPDF_CONFIG = pdfkit.configuration(wkhtmltopdf=PATHS["WKHTMLTOPDF"])
            PDF_MODE_ACTIVE = True
        except: pass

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
        if not cmd: break
        if " " in cmd:
            idx = int(cmd.split()[0]) - 1
            PATHS[keys[idx]] = cmd.split(" ", 1)[1].strip().strip('"')
            with open(PATH_CONFIG_FILE, 'w') as f: json.dump(PATHS, f, indent=4)
            load_configs()

def app_main():
    load_configs()
    while True:
        clear_screen()
        try:
            files = [f for f in os.listdir(DIRS["input"]) if os.path.splitext(f)[1].lower() in ['.pdf', '.png', '.docx']]
        except: files = []
        
        print("=== STUDYSTACK DASHBOARD ===")
        print(f" [0] Canvas Raider")
        print("-" * 30)
        print(f" [1] Source Files    : {len(files)} detected")
        print(f" [2] Split Files     : {SETTINGS['SPLIT_FILES']}")
        print(f" [3] Keep Master     : {SETTINGS['KEEP_MASTER_FILE']}")
        print(f" [4] Review Mode     : {SETTINGS['ENABLE_INTERACTIVE_MODE']}")
        print(f" [5] OCR Mode        : {SETTINGS['OCR_ENABLED']}")
        print(f" [6] Logic Setup     : {SETTINGS['LOGIC_MODE']} (<{SETTINGS['HARD_LIMIT_MB']}MB)")
        print(f" [7] Config Manager  : Save/Load")
        print(f" [8] PATH CONFIG     : Fix Poppler/Tesseract")
        print("\n  Enter = START PROCESSING  |  Q = Quit")
        
        c = input("\nINIT > ").strip().lower()
        if c == 'q': break
        elif c == '0': run_canvas_raider()
        elif c == '8': run_path_menu()
        elif c in ['2','3','4','5']:
            key = {'2':'SPLIT_FILES','3':'KEEP_MASTER_FILE','4':'ENABLE_INTERACTIVE_MODE','5':'OCR_ENABLED'}[c]
            SETTINGS[key] = not SETTINGS[key]
        elif c == '':
            print("\nInitializing processing engine...")
            time.sleep(1)

if __name__ == "__main__":
    try:
        app_main()
    except Exception:
        with open("CRASH_LOG.txt", "w") as f:
            traceback.print_exc(file=f)
        print("CRITICAL ERROR. Check 'CRASH_LOG.txt'.")
        input("Press Enter to close...")

add ocr support with poppler and tesserect but preserve all functionality like canvas raider, the sorting algorythm, the ui etc. add ui elements were needed
