# flickr-to-icloud

Prepare a **Flickr account export** for import into **Apple Photos / iCloud**: embed dates, titles, descriptions, tags, and GPS into your files, optionally sorted into album folders.

Works with the official Flickr download layout (`data-download-*` folders + `photo_<id>.json` sidecars).

## Requirements

- **Python 3.9+** (stdlib only — no `pip install` needed)
- **[ExifTool](https://exiftool.org/)** on your `PATH`

```bash
# macOS
brew install exiftool

# Debian / Ubuntu
sudo apt install libimage-exiftool-perl
```

## Flickr export layout

After requesting your data from Flickr, unzip so you have something like:

```
my-flickr-export/
├── data-download-1/
│   └── some-photo_1234567890_o.jpg
├── data-download-2/
│   └── ...
└── Datos/                    # or another folder with JSON sidecars
    ├── photo_1234567890.json
    └── ...
```

Point `--root` at the folder that **contains** the `data-download-*` directories (and, somewhere beneath it, the `photo_*.json` files). The script finds them automatically.

## Quick start

```bash
chmod +x flickr_to_icloud.py

# Preview (no copies, writes embed_report.txt)
./flickr_to_icloud.py --root /path/to/flickr-export --dry-run

# Recommended: metadata + folders by album (YYYY.MM.DD Album Name)
./flickr_to_icloud.py \
  --root /path/to/flickr-export \
  --by-album \
  --output /path/to/icloud-ready-by-album
```

Import the output folder in **Photos** (File → Import, or drag into the app). Photos will read embedded EXIF/IPTC/XMP on import.

## What it does

| Flickr JSON field | Written to file |
|-------------------|-----------------|
| `date_taken` | EXIF / QuickTime dates |
| `name` | Title (IPTC + XMP) |
| `description` | Caption (IPTC + XMP) |
| `tags` | Keywords |
| `geo` | GPS coordinates |
| `photopage` | XMP Source (traceability) |
| `albums` | Output subfolders (with `--by-album`) |

Album folders are named **`YYYY.MM.DD Album title`**, where the date is the **earliest** `date_taken` among photos in that album.

## Options

| Flag | Description |
|------|-------------|
| `--root PATH` | Flickr export root (default: script directory) |
| `--json-dir PATH` | Override auto-detected JSON folder |
| `--output PATH` | Output directory (default: `<root>/icloud-ready`) |
| `--by-album` | Organize into album subfolders |
| `--album-mode first\|each` | One album per photo, or a copy in every album |
| `--dry-run` | Report only; no file copies |
| `--limit N` | Process first N photos (testing) |
| `--photo-ids 1,2,3` | Process specific Flickr photo IDs |
| `--apply-flickr-rotation` | Set EXIF Orientation from JSON (may double-rotate) |

Run `./flickr_to_icloud.py --help` for full details.

## Limitations

- **`.mpg` video**: ExifTool cannot write metadata; files are copied only (see `embed_report.txt`).
- **Albums in Photos**: folder layout helps manual import; Apple Photos does not rebuild Flickr albums from folders alone.
- **HTML in descriptions**: Flickr exports may include HTML in `description`; it is embedded as-is.

## License

MIT — see [LICENSE](LICENSE).

## Contributing

Issues and pull requests welcome. Test with `--dry-run` and a small `--limit` before processing large exports.

---

## Español

### Uso rápido

```bash
./flickr_to_icloud.py \
  --root /ruta/a/tu-exportacion-flickr \
  --by-album \
  --output /ruta/a/icloud-ready-by-album
```

- **`--root`**: carpeta con los `data-download-*` (puede ser un subdirectorio del ZIP, p. ej. `Flickr/`).
- **`--by-album`**: crea carpetas `aaaa.mm.dd Nombre del álbum`.
- Los originales no se modifican; todo va a `--output`.
- Informe: `embed_report.txt` dentro de la carpeta de salida.
