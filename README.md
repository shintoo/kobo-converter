# Kobo DRM Removal Guide

Decrypt Kobo ebooks and optionally convert them for Kindle.

## Overview

`kobo_converter.py` removes DRM from Kobo kepub files using encryption keys stored in your Kobo Desktop database. It produces a standard, DRM-free EPUB that works in any reader. With the `--kindle` flag, it also converts to AZW3 format for Kindle devices.

## Prerequisites

- **Python 3.8+** — the script auto-installs its only dependency (`pycryptodome`) into a local venv
- **Kobo Desktop** — installed on Windows or macOS, with the target book synced/downloaded
- **Calibre** (optional) — only needed for Kindle conversion. [Download here](https://calibre-ebook.com/download).

## 1. Get Your Files

You need two files from your Kobo Desktop installation:

### Kobo.sqlite (the database)

| OS | Path |
| --- | --- |
| macOS | `~/Library/Application Support/Kobo/Kobo Desktop Edition/Kobo/Kobo.sqlite` |
| Windows | `%LOCALAPPDATA%\Kobo\Kobo Desktop Edition\Kobo\Kobo.sqlite` |

This database contains your account info and the per-page encryption keys for each book.

### The kepub file (the encrypted book)

| OS | Path |
| --- | --- |
| macOS | `~/Library/Application Support/Kobo/Kobo Desktop Edition/kepub/` |
| Windows | `%LOCALAPPDATA%\Kobo\Kobo Desktop Edition\kepub\` |

The kepub file is named by its volume ID (a UUID like `de177c7f-84dc-4988-bbfd-c89d21d05314`). The script will auto-detect it if you place it near the database or in the same directory as the script.

> **Tip:** If your Kobo Desktop is on a different computer, copy both the `Kobo.sqlite` file and the kepub file to the machine where you'll run the script. You'll also need the MAC addresses from that computer (see Step 2).

## 2. Get MAC Addresses (if needed)

Kobo DRM keys are derived from the MAC addresses of the computer where Kobo Desktop is installed. If you're running the script *on the same machine*, they're detected automatically. If you copied the files from another PC, you need the MAC addresses from that PC.

### Windows

```
ipconfig /all
```

Look for **Physical Address** lines. Copy all of them — the script will try each one.

### macOS

```
ifconfig | grep ether
```

### Linux

```
ip link show
```

## 3. Run the Script

### Basic usage (interactive)

```
python3 kobo_converter.py
```

The script will:

1. Auto-install dependencies (first run only)
2. Find your `Kobo.sqlite` (or ask for the path)
3. List your DRM-protected books and let you pick one
4. Find the kepub file (or ask for the path)
5. Detect MAC addresses and attempt decryption
6. If auto-detected MACs fail, prompt for manual entry
7. Save the DRM-free EPUB named after the book title

### With Kindle conversion

```
python3 kobo_converter.py --kindle
```

Same as above, plus converts the EPUB to AZW3 using Calibre's `ebook-convert`.

### Non-interactive (all flags)

```
python3 kobo_converter.py \
  --db path/to/Kobo.sqlite \
  --kepub path/to/volumeid \
  --mac 48:E7:DA:C4:94:BB \
  --mac 4A:E7:DA:C4:94:AB \
  --kindle \
  -o output.epub
```

### All options

| Flag | Description |
| --- | --- |
| `--db PATH` | Path to Kobo.sqlite |
| `--kepub PATH` | Path to encrypted kepub file |
| `--volume-id ID` | Volume ID (skip book selection) |
| `--mac ADDR` | MAC address (repeatable) |
| `--kindle` | Convert to AZW3 after decryption |
| `-o, --output PATH` | Output EPUB path |

## 4. Load onto Kindle

1. Connect your Kindle to your computer via USB
2. Copy the `.azw3` file to the `documents/` folder on the Kindle
3. Safely eject and disconnect
4. The book should appear in your Kindle library

> **Note:** If you only generated an EPUB (no `--kindle` flag), you can convert it later with Calibre: `ebook-convert book.epub book.azw3`

## Troubleshooting

### No books found in database

Make sure the book is synced/downloaded in Kobo Desktop. Open Kobo Desktop, find the book in your library, and click to download it. Then try again.

### Could not find a working decryption key

The DRM key is derived from the MAC addresses of the PC where Kobo Desktop registered the book. If you're running on a different machine, provide the MAC addresses from the original PC using `--mac` or enter them when prompted.

### Calibre ebook-convert not found

Install [Calibre](https://calibre-ebook.com/download). On macOS, if you installed Calibre as an app, the script checks `/Applications/calibre.app/` automatically. Otherwise, add it to your PATH or run `ebook-convert` manually.

### Kepub file not found

The encrypted book file is named by its volume ID (a UUID). Check the `kepub/` directory inside your Kobo Desktop data folder, or place it in the same directory as the script.

## How It Works

For the technically curious:

1. **Key derivation:** Kobo generates a device ID by hashing a secret salt + your network MAC address. This is combined with your Kobo user ID and hashed again to produce a 128-bit AES *user key*. There are 4 known salt values, so the script tries all combinations.

2. **Two-layer AES-ECB:** Each file in the EPUB has its own randomly-generated *content key*, stored (encrypted) in the `content_keys` table of `Kobo.sqlite`. The user key decrypts the content key; the content key decrypts the file. Both layers use AES in ECB mode.

3. **Validation:** The script tests candidate keys by decrypting a JPEG image and checking for the JPEG magic bytes (`FF D8 FF`). This confirms the correct key without needing to decrypt the entire book.

4. **Reassembly:** The decrypted files are written back into a standard ZIP/EPUB container, producing a DRM-free EPUB.

---

Built for personal use. Back up your purchases. Support authors.
