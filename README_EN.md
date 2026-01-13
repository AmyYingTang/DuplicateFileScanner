# 🔍 File Organizer

A zero-dependency macOS file organization tool with a web interface, offering two core features:

1. **Find Duplicates** - Locate and clean up duplicate photos, videos, and other files
2. **Verify Backup** - Confirm that files in a source directory are backed up elsewhere

## ✨ Features

- **Zero Dependencies** - Only requires Python 3, no third-party libraries needed
- **Web Interface** - Automatically opens browser, intuitive operation
- **Dual Mode** - Tab switching between "Find Duplicates" and "Verify Backup" modes
- **Multi-language Support** - 7 languages: English, 简体中文, 繁體中文, 日本語, Español, Français, Latina
- **Native Experience** - Uses macOS native dialogs for directory selection
- **Smart Detection** - Hash-based file comparison, unaffected by filenames
- **Flexible Filtering** - Select individual file extensions, supports custom types
- **Thumbnail Preview** - Image files show thumbnails, click to view full size
- **Instant Deletion** - Delete files directly from report, single or batch
- **Safety First** - Dry Run mode for preview, deleted files go to Trash (recoverable)

## 🚀 Quick Start

### Running

```bash
python3 find_duplicates_web.py
```

The program will automatically open your browser. If it doesn't, manually visit the address shown in terminal (e.g., `http://127.0.0.1:xxxxx`).

Press `Ctrl+C` to exit.

### System Requirements

- macOS (uses macOS-specific AppleScript and sips features)
- Python 3.x (included with macOS)

## 🌐 Language Support

The tool supports 7 languages:
- 简体中文 (Simplified Chinese)
- 繁體中文 (Traditional Chinese)
- English
- 日本語 (Japanese)
- Español (Spanish)
- Français (French)
- Latina (Latin) - For those studying classical languages! 📚

**Auto-detection**: On first launch, the tool detects your system language and applies it automatically. Your preference is saved for future use.

**Manual switching**: Use the dropdown in the top-right corner to change languages at any time.

## 📖 User Guide

### 1. Select Working Mode

Two tabs at the top of the page:

| Mode | Purpose |
|------|---------|
| 🔍 Find Duplicates | Find files with identical content across directories |
| ✅ Verify Backup | Confirm source directory files are backed up elsewhere |

### 2. Select File Types

5 preset file type categories:

| Category | Formats |
|----------|---------|
| 📷 Photos | jpg, jpeg, png, gif, heic, raw, cr2, nef... |
| 🎬 Videos | mp4, mov, avi, mkv, wmv, flv, webm... |
| 🎵 Audio | mp3, wav, flac, aac, m4a, ogg... |
| 📄 Documents | pdf, doc, docx, xls, xlsx, ppt, pptx... |
| 📦 Archives | zip, rar, 7z, tar, gz, dmg, iso... |

**How to use:**
- Click category checkbox: Select/deselect all formats in that category
- Click individual extension: Select/deselect specific format
- Custom extensions: Enter in text box, comma separated (e.g., `.psd, .ai, .sketch`)

---

## 🔍 Mode 1: Find Duplicates

### 3. Select Scan Directories

Click "+ Add Directory" to open macOS native folder picker.

- Add multiple directories
- Click "Remove" to delete added directories
- Tool automatically skips system caches and application data

### 4. Exclude Directories (Optional)

If you don't want to scan certain directories:

- Click "+ Add Exclusion" to select directories to exclude
- Excluded directories and all subdirectories will be skipped

### 5. Set Keep Strategy

When duplicates are found, choose which file to keep:

| Strategy | Description |
|----------|-------------|
| Keep oldest | Keep file with earliest modification time |
| Keep newest | Keep file with latest modification time |
| Keep shortest path | Keep file with shortest path (usually more "formal" location) |
| Keep longest path | Keep file with longest path |

**Priority Directory (Optional):**

Set a directory whose files should be prioritized for keeping.

---

## ✅ Mode 2: Verify Backup

Use this mode to verify that files in a source directory exist in backup directories.

### 3. Select Source Directory

Click "Select" to choose the directory you want to verify (and potentially delete from).

### 4. Select Backup Directories

Click "+ Add Backup Dir" to add one or more verification target directories.

### 5. View Results

After scanning:

- **✅ Backed up** - These files have identical content in backup directories, safe to delete
- **⚠️ Not backed up** - These files are not found in backup directories, verify before deleting

---

## ⚙️ Common Operations

### 6. Select Operation Mode

| Mode | Description |
|------|-------------|
| 🔍 Report Only (Dry Run) | **Recommended for first use**. Only scan and display results, no deletions |
| 🗑️ Move to Trash | Move files to Trash, can be recovered |
| ⚠️ Permanently Delete | Delete files directly, **cannot be recovered**, use with caution |

### 7. Start Scan

Click "🚀 Start Scan". Progress bar shows scan progress.

### 8. View Results and Delete Files

**Thumbnail Preview:**
- Image files show thumbnails, click to view full size
- Click file path to reveal in Finder

**Deletion Methods:**

| Method | Description |
|--------|-------------|
| Auto-delete during scan | Select "Move to Trash" or "Permanently Delete" mode |
| One-click delete backed up | In Verify Backup mode, click "🗑️ Delete all X backed up files" |
| Single file delete | Click "🗑️ Delete" button next to each file |
| Batch group delete | Click batch delete button at bottom of each group (Find Duplicates mode only) |

> 💡 **Tip**: Manually deleted files from the report are moved to Trash and can be recovered.

## 🔧 Adding Custom Languages

Want to add your own language? Here's how:

1. Open `find_duplicates_web.py` in a text editor
2. Find the `i18n` object in the `<script>` section (search for `const i18n = {`)
3. Copy an existing language block (e.g., `'en': {...}`)
4. Paste and modify:
   - Change the key to your language code (e.g., `'de'` for German)
   - Translate all values
5. Add your language to the dropdown in HTML (search for `<select id="langSelect"`):
   ```html
   <option value="de">Deutsch</option>
   ```
6. Save and restart

**Example structure:**
```javascript
'de': {
    title: '🔍 Datei-Organizer',
    tab_duplicate: '🔍 Duplikate finden',
    tab_backup: '✅ Backup überprüfen',
    // ... translate all keys from 'en' block
}
```

**Translation keys to include** (copy all from the `'en'` block):
- UI labels: `title`, `tab_duplicate`, `tab_backup`, `file_types`, etc.
- Category names: `cat_photos`, `cat_videos`, `cat_audio`, `cat_docs`, `cat_archives`
- Buttons: `add_dir`, `remove`, `select`, `clear`, `start_scan`, `stop`, etc.
- Messages: `alert_select_type`, `confirm_delete_warning`, `deleting`, etc.

## ⚠️ Notes

- **macOS Only**: Uses macOS-specific features (AppleScript for dialogs, sips for thumbnails)
- **First Scan**: Use "Dry Run" mode to preview before actual deletion
- **Large Files**: MD5 hash calculation may take time for large video files
- **Photos Library**: Can scan `~/Pictures/Photos Library.photoslibrary/originals/`

## 📝 Changelog

### v5.1
- Added multi-language support (7 languages)
- Auto-detect system language
- Language preference saved locally

### v5.0
- Added "Verify Backup" mode
- Tab switching between two modes
- One-click delete all backed up files
- Show backup location for verified files

### v4.1
- Added exclude directories feature

### v4.0
- Thumbnail preview (memory optimized)
- Image preview modal
- Instant delete from report
- Pagination (20 groups per page)

### v3.0
- Complete web UI rewrite
- Native macOS directory picker
- Progress bar with percentage
- Collapsible file type panel

## 📄 License

MIT License - Free to use and modify
