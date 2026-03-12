#!/usr/bin/env python3
"""
Kobo DRM Removal Tool
Interactively decrypt Kobo kepub files to epubs, and optionally convert for Kindle.
"""

import sys
import os
import subprocess

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
VENV_DIR = os.path.join(SCRIPT_DIR, '.venv')
VENV_PYTHON = os.path.join(VENV_DIR, 'bin', 'python3') if sys.platform != 'win32' else os.path.join(VENV_DIR, 'Scripts', 'python.exe')

# ── Bootstrap: ensure we're running inside the venv with pycryptodome ──────

def bootstrap_venv():
    """Create venv and install pycryptodome if needed, then re-exec."""
    if sys.prefix == VENV_DIR or os.environ.get('KOBO_DEDRM_BOOTSTRAPPED'):
        return  # already in venv

    try:
        from Crypto.Cipher import AES  # noqa: F401
        return  # already available
    except ImportError:
        pass

    print('\033[33m⚙ Setting up virtual environment...\033[0m')
    # (Re)create venv if missing or broken
    if os.path.isdir(VENV_DIR):
        # Check if pip works; if not, recreate
        ret = subprocess.call([VENV_PYTHON, '-m', 'pip', '--version'],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if ret != 0:
            import shutil as _shutil
            _shutil.rmtree(VENV_DIR)
    if not os.path.isdir(VENV_DIR):
        subprocess.check_call([sys.executable, '-m', 'venv', VENV_DIR])
    subprocess.check_call([VENV_PYTHON, '-m', 'pip', 'install', '-q', 'pycryptodome'])
    print('\033[32m✓ Dependencies installed.\033[0m\n')

    env = os.environ.copy()
    env['KOBO_DEDRM_BOOTSTRAPPED'] = '1'
    os.execve(VENV_PYTHON, [VENV_PYTHON] + sys.argv, env)

bootstrap_venv()

# ── Imports (available after bootstrap) ────────────────────────────────────

import argparse
import sqlite3
import base64
import binascii
import hashlib
import platform
import re
import shutil
import zipfile

from Crypto.Cipher import AES

# ── Constants ──────────────────────────────────────────────────────────────

KOBO_HASH_KEYS = ['88b3a2e13', 'XzUhGYdFp', 'NoCanLook', 'QJhwzAtXL']

KOBO_DB_PATHS = {
    'Darwin': [
        os.path.expanduser('~/Library/Application Support/Kobo/Kobo Desktop Edition/Kobo/Kobo.sqlite'),
    ],
    'Windows': [
        os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Kobo', 'Kobo Desktop Edition', 'Kobo', 'Kobo.sqlite'),
    ],
    'Linux': [
        os.path.expanduser('~/.config/Kobo/Kobo Desktop Edition/Kobo/Kobo.sqlite'),
    ],
}

# ── Helpers ────────────────────────────────────────────────────────────────

def color(text, code):
    if not sys.stdout.isatty():
        return text
    return f'\033[{code}m{text}\033[0m'

def green(text):  return color(text, '32')
def yellow(text): return color(text, '33')
def red(text):    return color(text, '31')
def bold(text):   return color(text, '1')
def dim(text):    return color(text, '2')

def status(msg):
    print(f'  {green("✓")} {msg}')

def warn(msg):
    print(f'  {yellow("⚠")} {msg}')

def error(msg):
    print(f'  {red("✗")} {msg}')

def prompt_path(label):
    """Prompt user for a file path, supporting drag-and-drop (which quotes paths)."""
    while True:
        raw = input(f'  {label}: ').strip().strip("'\"")
        if os.path.isfile(raw):
            return raw
        error(f'File not found: {raw}')

# ── MAC address detection ─────────────────────────────────────────────────

def detect_mac_addresses():
    """Auto-detect MAC addresses on this machine."""
    macs = set()
    system = platform.system()

    try:
        if system == 'Darwin':
            out = subprocess.check_output(['ifconfig'], text=True, stderr=subprocess.DEVNULL)
            for m in re.findall(r'ether\s+([0-9a-f:]{17})', out, re.I):
                macs.add(m.upper().replace(':', ':'))
        elif system == 'Windows':
            out = subprocess.check_output(['ipconfig', '/all'], text=True, stderr=subprocess.DEVNULL)
            for m in re.findall(r'Physical Address[.\s]*:\s*([0-9A-Fa-f-]{17})', out):
                macs.add(m.upper().replace('-', ':'))
        elif system == 'Linux':
            net_dir = '/sys/class/net'
            if os.path.isdir(net_dir):
                for iface in os.listdir(net_dir):
                    addr_file = os.path.join(net_dir, iface, 'address')
                    if os.path.isfile(addr_file):
                        with open(addr_file) as f:
                            addr = f.read().strip().upper()
                            if addr and addr != '00:00:00:00:00:00':
                                macs.add(addr)
    except Exception:
        pass

    return sorted(macs)

def prompt_mac_addresses():
    """Ask user to enter MAC addresses manually."""
    print()
    print(f'  {bold("Enter MAC addresses")} from the PC where Kobo Desktop is installed.')
    print(f'  {dim("Format: XX:XX:XX:XX:XX:XX (or XX-XX-XX-XX-XX-XX). One per line, blank line to finish.")}')
    macs = []
    while True:
        raw = input('  MAC: ').strip()
        if not raw:
            break
        normalized = raw.upper().replace('-', ':')
        if re.match(r'^[0-9A-F]{2}(:[0-9A-F]{2}){5}$', normalized):
            macs.append(normalized)
        else:
            error(f'Invalid format: {raw}')
    return macs

# ── Kobo.sqlite discovery ─────────────────────────────────────────────────

def find_kobo_db():
    """Search common paths for Kobo.sqlite."""
    system = platform.system()
    candidates = KOBO_DB_PATHS.get(system, [])
    # Also search in script directory
    for root, dirs, files in os.walk(SCRIPT_DIR):
        if 'Kobo.sqlite' in files:
            candidates.insert(0, os.path.join(root, 'Kobo.sqlite'))
        # Don't recurse into .venv or hidden dirs
        dirs[:] = [d for d in dirs if not d.startswith('.')]

    for path in candidates:
        if os.path.isfile(path):
            return path
    return None

# ── Database queries ───────────────────────────────────────────────────────

def list_drm_books(db_path):
    """Return list of DRM'd books: (volume_id, title, author)."""
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    # Get volume IDs that have content keys (i.e., DRM'd)
    # Title may be on child entries (ContentID LIKE 'volumeid!%'), not the top-level row
    rows = cursor.execute('''
        SELECT DISTINCT ck.volumeid,
            COALESCE(c.BookTitle, c2.BookTitle),
            COALESCE(c.Attribution, c2.Attribution)
        FROM content_keys ck
        LEFT JOIN content c ON c.ContentID = ck.volumeid
        LEFT JOIN content c2 ON c2.ContentID LIKE (ck.volumeid || '!%')
            AND c2.BookTitle IS NOT NULL
        WHERE ck.volumeid IS NOT NULL
        GROUP BY ck.volumeid
    ''').fetchall()
    conn.close()
    return [(vid, title or vid, author or '') for vid, title, author in rows]

def get_user_ids(db_path):
    conn = sqlite3.connect(db_path)
    rows = conn.execute('SELECT UserID FROM user').fetchall()
    conn.close()
    return [r[0] for r in rows]

def get_content_keys(db_path, volume_id):
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        'SELECT elementid, elementkey FROM content_keys WHERE volumeid = ?',
        (volume_id,)
    ).fetchall()
    conn.close()
    return {eid: base64.b64decode(ekey) for eid, ekey in rows}

# ── Key derivation ─────────────────────────────────────────────────────────

def derive_user_keys(user_ids, mac_addresses):
    """Derive all candidate user keys from user IDs and MAC addresses."""
    keys = []
    for hash_key in KOBO_HASH_KEYS:
        for mac in mac_addresses:
            device_id = hashlib.sha256((hash_key + mac).encode('ascii')).hexdigest()
            for uid in user_ids:
                user_key = hashlib.sha256((device_id + uid).encode('ascii')).hexdigest()
                keys.append(binascii.a2b_hex(user_key[32:]))
    return keys

# ── Decryption ─────────────────────────────────────────────────────────────

def unpad(data):
    pad_len = data[-1]
    if pad_len > 16 or pad_len == 0:
        return data
    return data[:-pad_len]

def try_decrypt(userkey, encrypted_page_key, encrypted_content):
    decrypted_key = AES.new(userkey, AES.MODE_ECB).decrypt(encrypted_page_key)
    decrypted = AES.new(decrypted_key, AES.MODE_ECB).decrypt(encrypted_content)
    return unpad(decrypted)

def find_correct_key(user_keys, content_keys, zin):
    """Try all user keys against a test file to find the working one."""
    # Prefer JPEG for magic-byte validation
    test_file, test_key = None, None
    for fname, key in content_keys.items():
        if fname.lower().endswith(('.jpg', '.jpeg')):
            test_file, test_key = fname, key
            break
    if test_file is None:
        test_file, test_key = next(iter(content_keys.items()))

    test_content = zin.read(test_file)
    if len(test_content) % 16 != 0:
        test_content += b'\x00' * (16 - len(test_content) % 16)

    is_jpeg = test_file.lower().endswith(('.jpg', '.jpeg'))

    for key in user_keys:
        try:
            decrypted = try_decrypt(key, test_key, test_content)
            if is_jpeg and decrypted[:3] == b'\xff\xd8\xff':
                return key
            elif not is_jpeg and decrypted[:5] == b'<?xml':
                return key
        except Exception:
            continue
    return None

def decrypt_book(kepub_path, content_keys, correct_key, output_path):
    """Decrypt the entire book and write DRM-free epub."""
    zin = zipfile.ZipFile(kepub_path, 'r')
    total = len(zin.namelist())
    encrypted_count = 0

    zout = zipfile.ZipFile(output_path, 'w', zipfile.ZIP_DEFLATED)
    for i, filename in enumerate(zin.namelist()):
        contents = zin.read(filename)
        if filename in content_keys:
            if len(contents) % 16 != 0:
                contents += b'\x00' * (16 - len(contents) % 16)
            contents = try_decrypt(correct_key, content_keys[filename], contents)
            encrypted_count += 1
        zout.writestr(filename, contents)

        # Progress
        pct = (i + 1) * 100 // total
        if sys.stdout.isatty():
            print(f'\r  Decrypting... {pct}% ({i+1}/{total})', end='', flush=True)

    if sys.stdout.isatty():
        print()
    zout.close()
    zin.close()
    return encrypted_count

# ── Kepub file discovery ──────────────────────────────────────────────────

def find_kepub_file(volume_id, db_path):
    """Look for the kepub file in standard locations."""
    # Check relative to Kobo.sqlite (Kobo Desktop stores kepubs in a sibling 'kepub/' dir)
    db_dir = os.path.dirname(db_path)
    candidates = [
        os.path.join(db_dir, 'kepub', volume_id),
        os.path.join(db_dir, volume_id),
        # Also check script directory
        os.path.join(SCRIPT_DIR, volume_id),
    ]
    # Search subdirectories of script dir
    for root, dirs, files in os.walk(SCRIPT_DIR):
        if volume_id in files:
            candidates.append(os.path.join(root, volume_id))
        dirs[:] = [d for d in dirs if not d.startswith('.')]

    for path in candidates:
        if os.path.isfile(path):
            return path
    return None

# ── Calibre conversion ────────────────────────────────────────────────────

def find_ebook_convert():
    """Find Calibre's ebook-convert binary."""
    # Check PATH first
    path = shutil.which('ebook-convert')
    if path:
        return path
    # Common install locations
    candidates = []
    if platform.system() == 'Darwin':
        candidates = [
            '/Applications/calibre.app/Contents/MacOS/ebook-convert',
        ]
    elif platform.system() == 'Windows':
        prog = os.environ.get('PROGRAMFILES', 'C:\\Program Files')
        candidates = [
            os.path.join(prog, 'Calibre2', 'ebook-convert.exe'),
            os.path.join(prog, 'Calibre', 'ebook-convert.exe'),
        ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None

def convert_to_kindle(epub_path, azw3_path):
    """Convert epub to AZW3 using Calibre."""
    converter = find_ebook_convert()
    if not converter:
        error('Calibre ebook-convert not found.')
        print(f'    Install Calibre from {bold("https://calibre-ebook.com")} or add it to your PATH.')
        return False
    status(f'Converting with: {dim(converter)}')
    try:
        subprocess.check_call([converter, epub_path, azw3_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except subprocess.CalledProcessError as e:
        error(f'Conversion failed (exit code {e.returncode})')
        return False

# ── Safe filename ─────────────────────────────────────────────────────────

def safe_filename(title):
    """Create a filesystem-safe filename from a book title."""
    # Remove characters unsafe for filesystems but keep unicode
    name = re.sub(r'[/<>:\"\\|?*]', '', title).strip()
    if not name:
        name = 'book'
    return name

# ── Main ───────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description='Decrypt Kobo DRM-protected books.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='Examples:\n  python3 kobo_dedrm.py\n  python3 kobo_dedrm.py --kindle\n  python3 kobo_dedrm.py --db path/to/Kobo.sqlite --volume-id abc-123',
    )
    parser.add_argument('--kindle', action='store_true', help='Also convert to AZW3 for Kindle')
    parser.add_argument('--db', metavar='PATH', help='Path to Kobo.sqlite')
    parser.add_argument('--kepub', metavar='PATH', help='Path to encrypted kepub file')
    parser.add_argument('--volume-id', metavar='ID', help='Volume ID to decrypt (skip interactive selection)')
    parser.add_argument('--mac', metavar='ADDR', action='append', help='MAC address (can specify multiple times)')
    parser.add_argument('-o', '--output', metavar='PATH', help='Output epub path')
    args = parser.parse_args()

    print()
    print(bold('  Kobo DRM Removal Tool'))
    print(f'  {dim("─" * 40)}')
    print()

    # ── Step 1: Find Kobo.sqlite ──────────────────────────────────────

    db_path = args.db
    if not db_path:
        db_path = find_kobo_db()
        if db_path:
            status(f'Found Kobo.sqlite: {dim(db_path)}')
        else:
            warn('Could not auto-detect Kobo.sqlite')
            db_path = prompt_path('Path to Kobo.sqlite')
    else:
        if not os.path.isfile(db_path):
            error(f'Database not found: {db_path}')
            sys.exit(1)
    status(f'Using database: {dim(db_path)}')

    # ── Step 2: List books / select one ───────────────────────────────

    volume_id = args.volume_id
    book_title = None

    if not volume_id:
        books = list_drm_books(db_path)
        if not books:
            error('No DRM-protected books found in database.')
            sys.exit(1)

        if len(books) == 1:
            volume_id, book_title, author = books[0]
            author_str = f' by {author}' if author else ''
            status(f'Found 1 book: {bold(book_title)}{author_str}')
        else:
            print(f'  {bold("DRM-protected books:")}')
            for i, (vid, title, author) in enumerate(books, 1):
                author_str = f' — {author}' if author else ''
                print(f'    {bold(str(i))}. {title}{author_str}')
                print(f'       {dim(vid)}')
            print()
            while True:
                choice = input(f'  Select book [1-{len(books)}]: ').strip()
                try:
                    idx = int(choice) - 1
                    if 0 <= idx < len(books):
                        volume_id, book_title, _ = books[idx]
                        break
                except ValueError:
                    pass
                error('Invalid selection.')
    else:
        # Look up title from DB (may be on child entries)
        conn = sqlite3.connect(db_path)
        row = conn.execute('SELECT BookTitle FROM content WHERE ContentID = ?', (volume_id,)).fetchone()
        if not row or not row[0]:
            row = conn.execute(
                "SELECT BookTitle FROM content WHERE ContentID LIKE ? AND BookTitle IS NOT NULL LIMIT 1",
                (volume_id + '!%',)
            ).fetchone()
        conn.close()
        book_title = row[0] if row else volume_id

    status(f'Volume ID: {dim(volume_id)}')

    # ── Step 3: Find kepub file ───────────────────────────────────────

    kepub_path = args.kepub
    if not kepub_path:
        kepub_path = find_kepub_file(volume_id, db_path)
        if kepub_path:
            status(f'Found kepub: {dim(kepub_path)}')
        else:
            warn('Could not find kepub file automatically.')
            kepub_path = prompt_path('Path to kepub file')
    else:
        if not os.path.isfile(kepub_path):
            error(f'Kepub file not found: {kepub_path}')
            sys.exit(1)
    status(f'Using kepub: {dim(kepub_path)}')

    # ── Step 4: Get keys from database ────────────────────────────────

    user_ids = get_user_ids(db_path)
    if not user_ids:
        error('No user accounts found in database.')
        sys.exit(1)
    status(f'Found {len(user_ids)} user account(s)')

    content_keys = get_content_keys(db_path, volume_id)
    if not content_keys:
        error('No content keys found for this volume. Is the book synced/downloaded?')
        sys.exit(1)
    status(f'Found {len(content_keys)} encrypted content keys')

    # ── Step 5: Detect MACs & derive user keys ────────────────────────

    mac_addresses = args.mac or []
    if not mac_addresses:
        mac_addresses = detect_mac_addresses()
        if mac_addresses:
            status(f'Detected {len(mac_addresses)} MAC address(es) on this machine')
        else:
            warn('Could not detect MAC addresses.')

    # Try decryption with auto-detected MACs
    print()
    print(f'  {bold("Attempting decryption...")}')

    zin = zipfile.ZipFile(kepub_path, 'r')
    correct_key = None

    if mac_addresses:
        user_keys = derive_user_keys(user_ids, mac_addresses)
        status(f'Trying {len(user_keys)} candidate keys...')
        correct_key = find_correct_key(user_keys, content_keys, zin)

    # If auto-detect failed, prompt for manual MAC entry
    if correct_key is None and not args.mac:
        warn('Auto-detected MACs did not produce a working key.')
        print(f'  {dim("The book was likely registered on a different computer.")}')
        manual_macs = prompt_mac_addresses()
        if manual_macs:
            user_keys = derive_user_keys(user_ids, manual_macs)
            status(f'Trying {len(user_keys)} candidate keys from manual MACs...')
            correct_key = find_correct_key(user_keys, content_keys, zin)

    zin.close()

    if correct_key is None:
        error('Could not find a working decryption key!')
        print(f'  {dim("Check that the MAC addresses match the PC where Kobo Desktop registered the book.")}')
        sys.exit(1)

    status(f'Found working key: {dim(correct_key.hex())}')

    # ── Step 6: Decrypt ───────────────────────────────────────────────

    title_safe = safe_filename(book_title) if book_title else 'book'
    output_path = args.output or os.path.join(SCRIPT_DIR, f'{title_safe}.epub')

    print()
    count = decrypt_book(kepub_path, content_keys, correct_key, output_path)
    status(f'Decrypted {count} encrypted files')
    size_mb = os.path.getsize(output_path) / (1024 * 1024)
    print()
    print(f'  {green("✓")} {bold("Saved:")} {output_path} ({size_mb:.1f} MB)')

    # ── Step 7: Kindle conversion (optional) ──────────────────────────

    if args.kindle:
        print()
        print(f'  {bold("Converting for Kindle...")}')
        azw3_path = output_path.rsplit('.', 1)[0] + '.azw3'
        if convert_to_kindle(output_path, azw3_path):
            size_mb = os.path.getsize(azw3_path) / (1024 * 1024)
            print(f'  {green("✓")} {bold("Saved:")} {azw3_path} ({size_mb:.1f} MB)')
            print()
            print(f'  {bold("To load onto Kindle:")}')
            print(f'    1. Connect Kindle via USB')
            print(f'    2. Copy {bold(os.path.basename(azw3_path))} to the {bold("documents/")} folder')
            print(f'    3. Eject and disconnect')

    print()


if __name__ == '__main__':
    main()
