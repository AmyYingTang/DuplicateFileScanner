#!/usr/bin/env python3
"""
File Organizer - Web UI v5.1
智能文件整理工具 - 网页版

Zero dependencies! Auto-opens browser after launch.
Supports native macOS directory picker dialog.

Usage: python3 find_duplicates_web.py
"""

import os
import sys
import json
import hashlib
import threading
import webbrowser
import subprocess
from pathlib import Path
from collections import defaultdict
from datetime import datetime
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import socket

# ============ File Type Definitions ============

FILE_CATEGORIES = {
    "照片": ['.jpg', '.jpeg', '.png', '.gif', '.bmp', '.tiff', '.tif',
             '.heic', '.heif', '.webp', '.raw', '.cr2', '.nef', '.arw',
             '.dng', '.orf', '.rw2', '.pef', '.sr2'],
    "视频": ['.mp4', '.mov', '.avi', '.mkv', '.wmv', '.flv', '.webm',
             '.m4v', '.mpg', '.mpeg', '.3gp', '.3g2', '.mts', '.m2ts',
             '.vob', '.ogv', '.mxf', '.rmvb', '.asf', '.divx'],
    "音频": ['.mp3', '.wav', '.flac', '.aac', '.m4a', '.wma', '.ogg',
             '.aiff', '.alac', '.opus'],
    "文档": ['.pdf', '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx',
             '.txt', '.rtf', '.odt', '.ods', '.odp'],
    "压缩包": ['.zip', '.rar', '.7z', '.tar', '.gz', '.bz2', '.xz',
              '.dmg', '.iso']
}

SKIP_DIRS = {
    '.Trash', '.Spotlight-V100', '.fseventsd', 'node_modules',
    '__pycache__', '.git', '.svn', 'Library/Caches',
    'Library/Application Support/Google/Chrome',
    'Library/Application Support/Firefox',
    'Library/Containers', 'Library/Group Containers',
    '.npm', '.cargo', '.rustup', '.pyenv', '.rbenv', '.nvm',
}

# ============ Global State ============

scan_state = {
    "running": False,
    "progress": "",
    "progress_percent": 0,
    "log": [],
    "duplicates": [],
    "stats": {}
}


def pick_directory():
    """使用 macOS 原生对话框选择目录 / Use macOS native dialog to select directory"""
    script = '''
    tell application "System Events"
        activate
    end tell
    set chosenFolder to choose folder with prompt "Select Directory"
    return POSIX path of chosenFolder
    '''
    try:
        result = subprocess.run(
            ['osascript', '-e', script],
            capture_output=True,
            text=True,
            timeout=60
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except:
        pass
    return None


def open_in_finder(filepath):
    """在 Finder 中显示文件"""
    try:
        subprocess.run(['open', '-R', filepath], check=False)
    except:
        pass


# 缩略图缓存目录
import tempfile
THUMB_CACHE_DIR = os.path.join(tempfile.gettempdir(), 'dup_finder_thumbs')
os.makedirs(THUMB_CACHE_DIR, exist_ok=True)


def generate_thumbnail(filepath, max_size=120):
    """使用 macOS sips 命令生成真正的缩略图"""
    try:
        # 用文件路径的hash作为缓存文件名
        path_hash = hashlib.md5(filepath.encode()).hexdigest()[:16]
        thumb_path = os.path.join(THUMB_CACHE_DIR, f"{path_hash}.jpg")
        
        # 如果缓存存在，直接返回
        if os.path.exists(thumb_path):
            with open(thumb_path, 'rb') as f:
                return f.read(), 'image/jpeg'
        
        # 使用 sips 生成缩略图
        # 先复制到临时文件（避免修改原图）
        temp_file = os.path.join(THUMB_CACHE_DIR, f"{path_hash}_temp.jpg")
        
        # 用 sips 转换并缩放
        result = subprocess.run(
            ['sips', '-s', 'format', 'jpeg', '-s', 'formatOptions', '60',
             '-Z', str(max_size), filepath, '--out', thumb_path],
            capture_output=True,
            timeout=10
        )
        
        if result.returncode == 0 and os.path.exists(thumb_path):
            with open(thumb_path, 'rb') as f:
                return f.read(), 'image/jpeg'
        
        return None, None
    except Exception as e:
        print(f"Thumbnail generation failed: {e}")
        return None, None


def get_mime_type(filepath):
    """根据扩展名返回 MIME 类型"""
    ext = Path(filepath).suffix.lower()
    mime_types = {
        '.jpg': 'image/jpeg',
        '.jpeg': 'image/jpeg',
        '.png': 'image/png',
        '.gif': 'image/gif',
        '.bmp': 'image/bmp',
        '.webp': 'image/webp',
        '.tiff': 'image/tiff',
        '.tif': 'image/tiff',
        '.heic': 'image/heic',
        '.heif': 'image/heif',
    }
    return mime_types.get(ext, 'application/octet-stream')


def should_skip_dir(dirpath):
    dirpath_str = str(dirpath)
    for skip in SKIP_DIRS:
        if skip in dirpath_str:
            return True
    dirname = Path(dirpath).name
    if dirname.startswith('.') and not dirname.endswith('.photoslibrary'):
        return True
    return False


def get_file_hash(filepath):
    hash_md5 = hashlib.md5()
    try:
        with open(filepath, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                hash_md5.update(chunk)
        return hash_md5.hexdigest()
    except:
        return None


def format_size(size_bytes):
    for unit in ['B', 'KB', 'MB', 'GB']:
        if size_bytes < 1024:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024
    return f"{size_bytes:.1f} TB"


def add_log(msg):
    scan_state["log"].append(msg)
    print(msg)


def run_scan(dirs, extensions, strategy, priority_dir, mode, exclude_dirs=None):
    """执行扫描"""
    global scan_state
    scan_state = {
        "running": True,
        "progress": "初始化...",
        "progress_percent": 0,
        "log": [],
        "duplicates": [],
        "stats": {}
    }
    
    if exclude_dirs is None:
        exclude_dirs = []
    
    # 将排除目录转为绝对路径集合
    exclude_paths = set()
    for d in exclude_dirs:
        exclude_paths.add(str(Path(d).expanduser().resolve()))
    
    def is_excluded(dirpath):
        """检查目录是否在排除列表中"""
        dirpath_str = str(dirpath)
        for exc in exclude_paths:
            if dirpath_str == exc or dirpath_str.startswith(exc + os.sep):
                return True
        return False
    
    try:
        add_log(f"🔍 Starting scan...")
        add_log(f"📂 Directories: {', '.join(dirs)}")
        if exclude_dirs:
            add_log(f"🚫 Excluding: {', '.join(exclude_dirs)}")
        add_log(f"📄 Extensions: {', '.join(sorted(extensions))}")
        
        all_files = []
        total_size = 0
        
        for scan_dir in dirs:
            if not scan_state["running"]:
                break
            
            root = Path(scan_dir).expanduser().resolve()
            if not root.exists():
                add_log(f"⚠️ Directory not found: {root}")
                continue
            
            for dirpath, dirnames, filenames in os.walk(root):
                if not scan_state["running"]:
                    break
                
                dirpath = Path(dirpath)
                
                # 检查是否是排除目录
                if is_excluded(dirpath):
                    dirnames[:] = []  # 不再遍历子目录
                    continue
                
                dirnames[:] = [d for d in dirnames if not should_skip_dir(dirpath / d) and not is_excluded(dirpath / d)]
                
                for filename in filenames:
                    filepath = dirpath / filename
                    if filepath.suffix.lower() in extensions:
                        try:
                            size = filepath.stat().st_size
                            if size > 0:
                                all_files.append(filepath)
                                total_size += size
                                if len(all_files) % 500 == 0:
                                    scan_state["progress"] = f"Found {len(all_files)} files..."
                        except:
                            pass
        
        if not scan_state["running"]:
            add_log("⏹️ Scan stopped")
            scan_state["running"] = False
            return
        
        add_log(f"✅ Found {len(all_files)} files, total size {format_size(total_size)}")
        
        scan_state["progress"] = "Calculating hashes..."
        size_groups = defaultdict(list)
        for f in all_files:
            try:
                size_groups[f.stat().st_size].append(f)
            except:
                pass
        
        potential = {s: fs for s, fs in size_groups.items() if len(fs) > 1}
        files_to_hash = sum(len(fs) for fs in potential.values())
        add_log(f"🔐 {files_to_hash} files need hash calculation")
        
        hash_groups = defaultdict(list)
        processed = 0
        
        for size, file_list in potential.items():
            if not scan_state["running"]:
                break
            for filepath in file_list:
                if not scan_state["running"]:
                    break
                file_hash = get_file_hash(filepath)
                if file_hash:
                    hash_groups[file_hash].append(filepath)
                processed += 1
                if processed % 50 == 0 or processed == files_to_hash:
                    percent = int((processed / files_to_hash) * 100) if files_to_hash > 0 else 0
                    scan_state["progress"] = f"Hash: {processed}/{files_to_hash}"
                    scan_state["progress_percent"] = percent
        
        if not scan_state["running"]:
            add_log("⏹️ Scan stopped")
            scan_state["running"] = False
            return
        
        duplicates = {h: fs for h, fs in hash_groups.items() if len(fs) > 1}
        
        if not duplicates:
            add_log("🎉 No duplicate files found!")
            scan_state["stats"] = {"groups": 0, "files": 0, "wasted": "0 B"}
            scan_state["running"] = False
            return
        
        total_groups = len(duplicates)
        total_dup_files = sum(len(fs) for fs in duplicates.values())
        total_wasted = sum(fs[0].stat().st_size * (len(fs) - 1) for fs in duplicates.values())
        
        scan_state["stats"] = {
            "groups": total_groups,
            "files": total_dup_files,
            "wasted": format_size(total_wasted)
        }
        
        add_log(f"📊 Found {total_groups} duplicate groups, can free {format_size(total_wasted)}")
        
        sorted_dups = sorted(
            duplicates.items(),
            key=lambda x: x[1][0].stat().st_size * (len(x[1]) - 1),
            reverse=True
        )
        
        result_groups = []
        deleted_count = 0
        deleted_size = 0
        
        for file_hash, files in sorted_dups:
            if not scan_state["running"]:
                break
            
            file_size = files[0].stat().st_size
            keep_file = select_file_to_keep(files, strategy, priority_dir)
            
            group_info = {
                "hash": file_hash,
                "size": format_size(file_size),
                "size_bytes": file_size,
                "files": []
            }
            
            for filepath in files:
                is_keep = (filepath == keep_file)
                mtime = datetime.fromtimestamp(filepath.stat().st_mtime).strftime('%Y-%m-%d %H:%M')
                
                group_info["files"].append({
                    "path": str(filepath),
                    "mtime": mtime,
                    "keep": is_keep
                })
                
                if not is_keep and mode != "dryrun":
                    try:
                        if mode == "trash":
                            os.system(f'osascript -e \'tell application "Finder" to delete POSIX file "{filepath}"\'')
                        else:
                            os.remove(filepath)
                        deleted_count += 1
                        deleted_size += file_size
                    except Exception as e:
                        add_log(f"⚠️ Delete failed: {filepath} - {e}")
            
            result_groups.append(group_info)
        
        scan_state["duplicates"] = result_groups
        
        if mode == "dryrun":
            add_log("✅ Scan complete (Dry Run mode, no files deleted)")
        else:
            add_log(f"✅ Done! Deleted {deleted_count} files, freed {format_size(deleted_size)}")
        
    except Exception as e:
        add_log(f"❌ Error: {e}")
    
    scan_state["running"] = False


def run_backup_verify(source_dir, backup_dirs, extensions, mode):
    """验证备份完整性"""
    global scan_state
    scan_state = {
        "running": True,
        "progress": "初始化...",
        "progress_percent": 0,
        "log": [],
        "duplicates": [],
        "stats": {},
        "scan_mode": "backup"
    }
    
    try:
        add_log(f"✅ Verifying backup integrity...")
        add_log(f"📂 Source: {source_dir}")
        add_log(f"💾 Backup dirs: {', '.join(backup_dirs)}")
        
        source_path = Path(source_dir).expanduser().resolve()
        if not source_path.exists():
            add_log(f"❌ Source directory not found: {source_path}")
            scan_state["running"] = False
            return
        
        # 第一步：收集源目录的所有文件
        add_log(f"📄 Scanning source directory...")
        source_files = []
        
        for dirpath, dirnames, filenames in os.walk(source_path):
            if not scan_state["running"]:
                break
            
            dirpath_p = Path(dirpath)
            dirnames[:] = [d for d in dirnames if not should_skip_dir(dirpath_p / d)]
            
            for filename in filenames:
                filepath = dirpath_p / filename
                if filepath.suffix.lower() in extensions:
                    try:
                        size = filepath.stat().st_size
                        if size > 0:
                            source_files.append(filepath)
                            if len(source_files) % 200 == 0:
                                scan_state["progress"] = f"Source: found {len(source_files)} files..."
                    except:
                        pass
        
        if not scan_state["running"]:
            add_log("⏹️ Stopped")
            scan_state["running"] = False
            return
        
        add_log(f"✅ Source has {len(source_files)} files")
        
        if len(source_files) == 0:
            add_log("⚠️ No matching files found in source directory")
            scan_state["stats"] = {"total": 0, "backed_up": 0, "not_backed_up": 0}
            scan_state["running"] = False
            return
        
        # 第二步：计算源文件的哈希
        add_log(f"🔐 Calculating source file hashes...")
        source_file_info = []  # [(filepath, hash, size), ...]
        
        for i, filepath in enumerate(source_files):
            if not scan_state["running"]:
                break
            
            file_hash = get_file_hash(filepath)
            if file_hash:
                source_file_info.append((filepath, file_hash, filepath.stat().st_size))
            
            if (i + 1) % 50 == 0 or i == len(source_files) - 1:
                percent = int(((i + 1) / len(source_files)) * 40)
                scan_state["progress"] = f"Source hash: {i + 1}/{len(source_files)}"
                scan_state["progress_percent"] = percent
        
        if not scan_state["running"]:
            add_log("⏹️ Stopped")
            scan_state["running"] = False
            return
        
        add_log(f"✅ Source file hashes calculated")
        
        # 第三步：扫描备份目录，建立哈希索引
        add_log(f"💾 Scanning backup directories...")
        backup_hashes = {}  # hash -> filepath
        backup_file_count = 0
        
        # 先统计总数
        total_backup_files = 0
        for backup_dir in backup_dirs:
            backup_path = Path(backup_dir).expanduser().resolve()
            if not backup_path.exists():
                continue
            for dirpath, dirnames, filenames in os.walk(backup_path):
                dirpath_p = Path(dirpath)
                dirnames[:] = [d for d in dirnames if not should_skip_dir(dirpath_p / d)]
                for filename in filenames:
                    filepath = dirpath_p / filename
                    if filepath.suffix.lower() in extensions:
                        try:
                            if filepath.stat().st_size > 0:
                                total_backup_files += 1
                        except:
                            pass
        
        add_log(f"💾 Backup dirs have {total_backup_files} files to process")
        
        # 计算备份文件哈希
        for backup_dir in backup_dirs:
            if not scan_state["running"]:
                break
            
            backup_path = Path(backup_dir).expanduser().resolve()
            if not backup_path.exists():
                add_log(f"⚠️ Backup directory not found: {backup_path}")
                continue
            
            for dirpath, dirnames, filenames in os.walk(backup_path):
                if not scan_state["running"]:
                    break
                
                dirpath_p = Path(dirpath)
                dirnames[:] = [d for d in dirnames if not should_skip_dir(dirpath_p / d)]
                
                for filename in filenames:
                    filepath = dirpath_p / filename
                    if filepath.suffix.lower() in extensions:
                        try:
                            if filepath.stat().st_size > 0:
                                file_hash = get_file_hash(filepath)
                                if file_hash and file_hash not in backup_hashes:
                                    backup_hashes[file_hash] = filepath
                                
                                backup_file_count += 1
                                if backup_file_count % 50 == 0:
                                    percent = 40 + int((backup_file_count / max(total_backup_files, 1)) * 55)
                                    scan_state["progress"] = f"Backup hash: {backup_file_count}/{total_backup_files}"
                                    scan_state["progress_percent"] = min(percent, 95)
                        except:
                            pass
        
        if not scan_state["running"]:
            add_log("⏹️ Stopped")
            scan_state["running"] = False
            return
        
        # 第四步：对比结果
        backed_up = []  # 已备份的文件
        not_backed_up = []  # 未备份的文件
        
        for filepath, file_hash, file_size in source_file_info:
            if file_hash in backup_hashes:
                backed_up.append({
                    "source": filepath,
                    "backup": backup_hashes[file_hash],
                    "hash": file_hash,
                    "size": file_size
                })
            else:
                not_backed_up.append({
                    "source": filepath,
                    "hash": file_hash,
                    "size": file_size
                })
        
        # 统计
        backed_up_count = len(backed_up)
        not_backed_up_count = len(not_backed_up)
        backed_up_size = sum(f["size"] for f in backed_up)
        not_backed_up_size = sum(f["size"] for f in not_backed_up)
        
        scan_state["stats"] = {
            "total": len(source_file_info),
            "backed_up": backed_up_count,
            "not_backed_up": not_backed_up_count,
            "backed_up_size": format_size(backed_up_size),
            "not_backed_up_size": format_size(not_backed_up_size)
        }
        
        add_log(f"📊 Verification complete!")
        add_log(f"   ✅ Backed up: {backed_up_count} files ({format_size(backed_up_size)})")
        add_log(f"   ⚠️ Not backed up: {not_backed_up_count} files ({format_size(not_backed_up_size)})")
        
        # 构建结果
        results = []
        
        # 先添加未备份的（按大小排序）
        not_backed_up.sort(key=lambda x: x["size"], reverse=True)
        for item in not_backed_up:
            filepath = item["source"]
            mtime = datetime.fromtimestamp(filepath.stat().st_mtime).strftime('%Y-%m-%d %H:%M')
            results.append({
                "type": "not_backed_up",
                "size": format_size(item["size"]),
                "size_bytes": item["size"],
                "files": [{
                    "path": str(filepath),
                    "mtime": mtime,
                    "keep": True
                }]
            })
        
        # 再添加已备份的（按大小排序）
        backed_up.sort(key=lambda x: x["size"], reverse=True)
        for item in backed_up:
            filepath = item["source"]
            backup_path = item["backup"]
            mtime = datetime.fromtimestamp(filepath.stat().st_mtime).strftime('%Y-%m-%d %H:%M')
            results.append({
                "type": "backed_up",
                "size": format_size(item["size"]),
                "size_bytes": item["size"],
                "backup_path": str(backup_path),
                "files": [{
                    "path": str(filepath),
                    "mtime": mtime,
                    "keep": False
                }]
            })
        
        scan_state["duplicates"] = results
        scan_state["progress_percent"] = 100
        
        # 如果选择了删除模式
        if mode != "dryrun":
            deleted_count = 0
            deleted_size = 0
            for item in backed_up:
                filepath = item["source"]
                try:
                    file_size = item["size"]
                    if mode == "trash":
                        os.system(f'osascript -e \'tell application "Finder" to delete POSIX file "{filepath}"\'')
                    else:
                        os.remove(filepath)
                    deleted_count += 1
                    deleted_size += file_size
                except Exception as e:
                    add_log(f"⚠️ Delete failed: {filepath} - {e}")
            
            add_log(f"✅ Deleted {deleted_count} backed up files, freed {format_size(deleted_size)}")
        else:
            add_log("✅ Dry Run mode, no files deleted")
        
    except Exception as e:
        add_log(f"❌ Error: {e}")
    
    scan_state["running"] = False


def select_file_to_keep(files, strategy, priority_dir):
    candidates = files
    
    if priority_dir:
        priority_files = [f for f in files if str(f).startswith(priority_dir)]
        if priority_files:
            candidates = priority_files
    
    if strategy == "oldest":
        return min(candidates, key=lambda f: f.stat().st_mtime)
    elif strategy == "newest":
        return max(candidates, key=lambda f: f.stat().st_mtime)
    elif strategy == "shortest_path":
        return min(candidates, key=lambda f: len(str(f)))
    elif strategy == "longest_path":
        return max(candidates, key=lambda f: len(str(f)))
    return candidates[0]


# ============ HTML 页面 ============

def get_html_page():
    file_categories_json = json.dumps(FILE_CATEGORIES, ensure_ascii=False)
    return '''<!DOCTYPE html>
<html lang="zh">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>重复文件查找工具</title>
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; }
        body {
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            background: linear-gradient(135deg, #1a1a2e 0%, #16213e 100%);
            min-height: 100vh;
            color: #eee;
            padding: 20px;
        }
        .container { max-width: 1000px; margin: 0 auto; }
        
        /* Tab 样式 */
        .tabs {
            display: flex;
            margin-bottom: 20px;
            background: rgba(255,255,255,0.05);
            border-radius: 12px;
            padding: 5px;
        }
        .tab {
            flex: 1;
            padding: 15px 20px;
            text-align: center;
            cursor: pointer;
            border-radius: 10px;
            font-size: 1em;
            font-weight: 500;
            color: #888;
            transition: all 0.3s;
        }
        .tab:hover { color: #ccc; }
        .tab.active {
            background: linear-gradient(90deg, #00d2ff, #3a7bd5);
            color: #fff;
        }
        .tab-content { display: none; }
        .tab-content.active { display: block; }
        
        h1 {
            text-align: center;
            margin-bottom: 30px;
            font-size: 2em;
            background: linear-gradient(90deg, #00d2ff, #3a7bd5);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
        }
        .card {
            background: rgba(255,255,255,0.05);
            border-radius: 16px;
            padding: 20px;
            margin-bottom: 20px;
            backdrop-filter: blur(10px);
            border: 1px solid rgba(255,255,255,0.1);
        }
        .card h2 {
            font-size: 1.1em;
            margin-bottom: 15px;
            color: #00d2ff;
        }
        .card h2.collapsible {
            cursor: pointer;
            display: flex;
            align-items: center;
            justify-content: space-between;
            user-select: none;
        }
        .card h2.collapsible:hover {
            color: #3a7bd5;
        }
        .card h2.collapsible::after {
            content: '▼';
            font-size: 0.8em;
            transition: transform 0.3s;
        }
        .card h2.collapsible.collapsed::after {
            transform: rotate(-90deg);
        }
        .collapsible-content {
            overflow: hidden;
            transition: max-height 0.3s ease-out;
        }
        .collapsible-content.collapsed {
            max-height: 0 !important;
        }
        .category-section {
            margin-bottom: 20px;
            padding: 15px;
            background: rgba(0,0,0,0.2);
            border-radius: 12px;
        }
        .category-header {
            display: flex;
            align-items: center;
            gap: 10px;
            margin-bottom: 12px;
            padding-bottom: 10px;
            border-bottom: 1px solid rgba(255,255,255,0.1);
        }
        .category-header input[type="checkbox"] { width: 18px; height: 18px; }
        .category-header label { font-weight: 600; font-size: 1em; cursor: pointer; }
        .category-header small { color: #888; margin-left: auto; }
        .ext-grid { display: flex; flex-wrap: wrap; gap: 8px; }
        .ext-item {
            display: flex;
            align-items: center;
            gap: 5px;
            padding: 5px 10px;
            background: rgba(255,255,255,0.05);
            border-radius: 6px;
            font-size: 0.85em;
            cursor: pointer;
            transition: all 0.2s;
        }
        .ext-item:hover { background: rgba(255,255,255,0.1); }
        .ext-item input { cursor: pointer; }
        .ext-item label { cursor: pointer; font-family: Monaco, monospace; }
        input[type="text"] {
            width: 100%;
            padding: 12px;
            border: 1px solid rgba(255,255,255,0.2);
            border-radius: 8px;
            background: rgba(0,0,0,0.3);
            color: #fff;
            font-size: 14px;
            margin-top: 10px;
        }
        input[type="text"]:focus { outline: none; border-color: #00d2ff; }
        
        /* 目录选择样式 */
        .dir-picker { margin-top: 10px; }
        .dir-list {
            display: flex;
            flex-direction: column;
            gap: 8px;
            margin-bottom: 10px;
        }
        .dir-item {
            display: flex;
            align-items: center;
            gap: 10px;
            padding: 10px 15px;
            background: rgba(0,0,0,0.3);
            border-radius: 8px;
            font-family: Monaco, monospace;
            font-size: 0.9em;
        }
        .dir-item .path { flex: 1; word-break: break-all; }
        .dir-item .remove-btn {
            background: rgba(255,107,107,0.2);
            border: none;
            color: #ff6b6b;
            padding: 5px 10px;
            border-radius: 4px;
            cursor: pointer;
            font-size: 0.85em;
        }
        .dir-item .remove-btn:hover { background: rgba(255,107,107,0.4); }
        .add-dir-btn {
            background: rgba(0,210,255,0.1);
            border: 1px dashed rgba(0,210,255,0.5);
            color: #00d2ff;
            padding: 12px;
            border-radius: 8px;
            cursor: pointer;
            width: 100%;
            font-size: 0.95em;
            transition: all 0.2s;
        }
        .add-dir-btn:hover { background: rgba(0,210,255,0.2); }
        .empty-hint {
            color: #888;
            font-size: 0.9em;
            text-align: center;
            padding: 15px;
        }
        .exclude-list .dir-item {
            background: rgba(255,107,107,0.1);
            border-left: 3px solid #ff6b6b;
        }
        
        /* 优先目录样式 */
        .priority-dir-display {
            display: flex;
            align-items: center;
            gap: 10px;
            margin-top: 10px;
        }
        .priority-dir-display .path {
            flex: 1;
            padding: 10px 15px;
            background: rgba(0,0,0,0.3);
            border-radius: 8px;
            font-family: Monaco, monospace;
            font-size: 0.9em;
            color: #51cf66;
        }
        .priority-dir-display .path.empty {
            color: #888;
            font-style: italic;
        }
        .priority-dir-btns {
            display: flex;
            gap: 8px;
        }
        .priority-dir-btns button {
            padding: 8px 15px;
            border: none;
            border-radius: 6px;
            cursor: pointer;
            font-size: 0.85em;
        }
        .priority-dir-btns .select-btn {
            background: rgba(0,210,255,0.2);
            color: #00d2ff;
        }
        .priority-dir-btns .clear-btn {
            background: rgba(255,107,107,0.2);
            color: #ff6b6b;
        }
        
        .radio-group { display: flex; flex-wrap: wrap; gap: 10px; }
        .radio-item {
            display: flex;
            align-items: center;
            gap: 8px;
            padding: 10px 15px;
            background: rgba(255,255,255,0.05);
            border-radius: 8px;
            cursor: pointer;
        }
        .radio-item:hover { background: rgba(255,255,255,0.1); }
        .radio-item input { cursor: pointer; }
        .radio-item label { cursor: pointer; font-size: 0.9em; }
        .mode-warning { color: #ff6b6b; }
        .mode-safe { color: #51cf66; }
        .btn-group { display: flex; gap: 10px; flex-wrap: wrap; }
        button {
            padding: 12px 30px;
            border: none;
            border-radius: 8px;
            font-size: 1em;
            cursor: pointer;
            transition: all 0.2s;
        }
        .btn-primary {
            background: linear-gradient(90deg, #00d2ff, #3a7bd5);
            color: #fff;
        }
        .btn-primary:hover { transform: translateY(-2px); box-shadow: 0 5px 20px rgba(0,210,255,0.3); }
        .btn-primary:disabled { opacity: 0.5; cursor: not-allowed; transform: none; }
        .btn-secondary { background: rgba(255,255,255,0.1); color: #fff; }
        .btn-secondary:hover { background: rgba(255,255,255,0.2); }
        #progress {
            margin-top: 15px;
            display: none;
        }
        .progress-text {
            text-align: center;
            margin-bottom: 8px;
            font-size: 0.9em;
        }
        .progress-bar-container {
            background: rgba(0,0,0,0.3);
            border-radius: 10px;
            height: 20px;
            overflow: hidden;
        }
        .progress-bar {
            height: 100%;
            background: linear-gradient(90deg, #00d2ff, #3a7bd5);
            border-radius: 10px;
            transition: width 0.3s ease;
            width: 0%;
        }
        #log {
            background: rgba(0,0,0,0.4);
            border-radius: 8px;
            padding: 15px;
            max-height: 200px;
            overflow-y: auto;
            font-family: Monaco, monospace;
            font-size: 0.85em;
            line-height: 1.6;
            white-space: pre-wrap;
        }
        .stats {
            display: grid;
            grid-template-columns: repeat(3, 1fr);
            gap: 15px;
            margin-bottom: 20px;
        }
        .stat-item {
            text-align: center;
            padding: 20px;
            background: rgba(255,255,255,0.05);
            border-radius: 12px;
        }
        .stat-value {
            font-size: 2em;
            font-weight: bold;
            background: linear-gradient(90deg, #00d2ff, #3a7bd5);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
        }
        .stat-label { color: #888; margin-top: 5px; }
        .dup-group {
            background: rgba(255,255,255,0.03);
            border-radius: 12px;
            padding: 15px;
            margin-bottom: 15px;
            border-left: 3px solid #3a7bd5;
        }
        .dup-header {
            display: flex;
            justify-content: space-between;
            margin-bottom: 10px;
            font-size: 0.9em;
            color: #888;
        }
        .dup-file {
            display: flex;
            align-items: center;
            gap: 10px;
            padding: 8px 12px;
            margin: 5px 0;
            background: rgba(0,0,0,0.2);
            border-radius: 6px;
            font-size: 0.85em;
        }
        .dup-file.keep { border-left: 3px solid #51cf66; }
        .dup-file.delete { border-left: 3px solid #ff6b6b; opacity: 0.7; }
        .dup-file .status { font-weight: bold; min-width: 50px; }
        .dup-file .path { 
            word-break: break-all; 
            flex: 1; 
            cursor: pointer;
            color: #7ec8e3;
            text-decoration: none;
        }
        .dup-file .path:hover { 
            text-decoration: underline;
            color: #00d2ff;
        }
        .dup-file .mtime { color: #888; font-size: 0.85em; }
        .dup-file .delete-btn {
            background: rgba(255,107,107,0.2);
            border: none;
            color: #ff6b6b;
            padding: 5px 10px;
            border-radius: 4px;
            cursor: pointer;
            font-size: 0.8em;
            white-space: nowrap;
        }
        .dup-file .delete-btn:hover { background: rgba(255,107,107,0.4); }
        .dup-file .delete-btn:disabled { opacity: 0.3; cursor: not-allowed; }
        .dup-file .deleted-label {
            color: #888;
            font-size: 0.8em;
            padding: 5px 10px;
        }
        .dup-group .group-actions {
            display: flex;
            gap: 10px;
            margin-top: 10px;
            padding-top: 10px;
            border-top: 1px solid rgba(255,255,255,0.1);
        }
        .dup-group .group-delete-btn {
            background: rgba(255,107,107,0.15);
            border: 1px solid rgba(255,107,107,0.3);
            color: #ff6b6b;
            padding: 8px 15px;
            border-radius: 6px;
            cursor: pointer;
            font-size: 0.85em;
        }
        .dup-group .group-delete-btn:hover { background: rgba(255,107,107,0.3); }
        .dup-group .group-delete-btn:disabled { opacity: 0.3; cursor: not-allowed; }
        .dup-file .thumbnail {
            width: 60px;
            height: 60px;
            object-fit: cover;
            border-radius: 4px;
            cursor: pointer;
            flex-shrink: 0;
        }
        .dup-file .thumbnail:hover {
            transform: scale(1.05);
            box-shadow: 0 0 10px rgba(0,210,255,0.5);
        }
        .dup-file .no-thumb {
            width: 60px;
            height: 60px;
            background: rgba(255,255,255,0.05);
            border-radius: 4px;
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 1.5em;
            flex-shrink: 0;
        }
        
        /* 图片预览弹窗 */
        .preview-modal {
            position: fixed;
            top: 0; left: 0; right: 0; bottom: 0;
            background: rgba(0,0,0,0.9);
            display: flex;
            align-items: center;
            justify-content: center;
            z-index: 2000;
            cursor: pointer;
        }
        .preview-modal.hidden { display: none; }
        .preview-modal img {
            max-width: 90%;
            max-height: 90%;
            border-radius: 8px;
        }
        .preview-modal .close-hint {
            position: absolute;
            top: 20px;
            right: 30px;
            color: #888;
            font-size: 0.9em;
        }
        
        /* 分页控制 */
        .pagination {
            display: flex;
            justify-content: center;
            align-items: center;
            gap: 15px;
            margin-top: 20px;
            padding: 15px;
            background: rgba(0,0,0,0.2);
            border-radius: 8px;
        }
        .pagination button {
            padding: 8px 20px;
            font-size: 0.9em;
        }
        .pagination .page-info {
            color: #888;
        }
        .keep .status { color: #51cf66; }
        .delete .status { color: #ff6b6b; }
        
        .loading-overlay {
            position: fixed;
            top: 0; left: 0; right: 0; bottom: 0;
            background: rgba(0,0,0,0.7);
            display: flex;
            align-items: center;
            justify-content: center;
            z-index: 1000;
        }
        .loading-overlay.hidden { display: none; }
        .loading-text { color: #fff; font-size: 1.2em; }
        
        /* 语言选择器 */
        .lang-selector {
            position: fixed;
            top: 15px;
            right: 20px;
            z-index: 100;
        }
        .lang-selector select {
            background: rgba(255,255,255,0.1);
            border: 1px solid rgba(255,255,255,0.2);
            border-radius: 8px;
            color: #fff;
            padding: 8px 12px;
            font-size: 0.9em;
            cursor: pointer;
            outline: none;
        }
        .lang-selector select:hover {
            background: rgba(255,255,255,0.15);
        }
        .lang-selector select option {
            background: #1a1a2e;
            color: #fff;
        }
    </style>
</head>
<body>
    <!-- 语言选择器 -->
    <div class="lang-selector">
        <select id="langSelect" onchange="changeLanguage(this.value)">
            <option value="zh-CN">简体中文</option>
            <option value="zh-TW">繁體中文</option>
            <option value="en">English</option>
            <option value="ja">日本語</option>
            <option value="es">Español</option>
            <option value="fr">Français</option>
            <option value="la">Latina</option>
        </select>
    </div>
    
    <div class="container">
        <h1 data-i18n="title">🔍 文件整理工具</h1>
        
        <!-- Tab 切换 -->
        <div class="tabs">
            <div class="tab active" onclick="switchTab('duplicate')" data-i18n="tab_duplicate">🔍 查找重复文件</div>
            <div class="tab" onclick="switchTab('backup')" data-i18n="tab_backup">✅ 验证备份完整性</div>
        </div>
        
        <!-- 文件类型（两个模式共用） -->
        <div class="card">
            <h2 class="collapsible collapsed" onclick="toggleCollapse(this)" data-i18n="file_types">📁 文件类型</h2>
            <div class="collapsible-content collapsed" id="fileTypesContent">
                <div id="fileTypes"></div>
                <input type="text" id="customExt" data-i18n-placeholder="custom_ext_placeholder" placeholder="自定义扩展名（逗号分隔，如: .psd, .ai, .ts）">
            </div>
        </div>
        
        <!-- ===== 查找重复模式的目录配置 ===== -->
        <div id="duplicateMode" class="tab-content active">
            <!-- 扫描目录 -->
            <div class="card">
                <h2 data-i18n="scan_dirs">📂 扫描目录</h2>
                <div class="dir-picker">
                    <div class="dir-list" id="scanDirList">
                        <div class="empty-hint" data-i18n="scan_dirs_hint">点击下方按钮添加要扫描的目录</div>
                    </div>
                    <button class="add-dir-btn" onclick="addDir('scan')" data-i18n="add_dir">+ 添加目录</button>
                </div>
            </div>
            
            <!-- 排除目录 -->
            <div class="card">
                <h2 data-i18n="exclude_dirs">🚫 排除目录（可选）</h2>
                <p style="color:#888; font-size:0.9em; margin-bottom:10px;" data-i18n="exclude_dirs_desc">这些目录及其子目录会被跳过，不参与扫描</p>
                <div class="dir-picker">
                    <div class="dir-list exclude-list" id="excludeDirList">
                        <div class="empty-hint" data-i18n="no_exclude_dirs">无排除目录</div>
                    </div>
                    <button class="add-dir-btn" onclick="addDir('exclude')" data-i18n="add_exclude_dir">+ 添加排除目录</button>
                </div>
            </div>
            
            <!-- 保留策略 -->
            <div class="card">
                <h2 data-i18n="keep_strategy">🎯 保留策略</h2>
                <div class="radio-group">
                    <div class="radio-item">
                        <input type="radio" name="strategy" id="oldest" value="oldest" checked>
                        <label for="oldest" data-i18n="keep_oldest">保留最早的</label>
                    </div>
                    <div class="radio-item">
                        <input type="radio" name="strategy" id="newest" value="newest">
                        <label for="newest" data-i18n="keep_newest">保留最新的</label>
                    </div>
                    <div class="radio-item">
                        <input type="radio" name="strategy" id="shortest" value="shortest_path">
                        <label for="shortest" data-i18n="keep_shortest">保留路径最短的</label>
                    </div>
                    <div class="radio-item">
                        <input type="radio" name="strategy" id="longest" value="longest_path">
                        <label for="longest" data-i18n="keep_longest">保留路径最长的</label>
                    </div>
                </div>
                
                <div style="margin-top: 15px;">
                    <label style="color: #888; font-size: 0.9em;" data-i18n="priority_dir_label">优先保留此目录下的文件（可选）：</label>
                    <div class="priority-dir-display">
                        <div class="path empty" id="priorityDirPath" data-i18n="not_set">未设置</div>
                        <div class="priority-dir-btns">
                            <button class="select-btn" onclick="selectPriorityDir()" data-i18n="select">选择</button>
                            <button class="clear-btn" onclick="clearPriorityDir()" data-i18n="clear">清除</button>
                        </div>
                    </div>
                </div>
            </div>
        </div>
        
        <!-- ===== 验证备份模式的目录配置 ===== -->
        <div id="backupMode" class="tab-content">
            <!-- 待删除目录 -->
            <div class="card">
                <h2 data-i18n="source_dir">📂 待验证目录（源目录）</h2>
                <p style="color:#888; font-size:0.9em; margin-bottom:10px;" data-i18n="source_dir_desc">要检查的目录，确认其中的文件是否都已备份</p>
                <div class="dir-picker">
                    <div class="priority-dir-display">
                        <div class="path empty" id="sourceDirPath" data-i18n="click_to_select">点击右侧按钮选择目录</div>
                        <div class="priority-dir-btns">
                            <button class="select-btn" onclick="selectSourceDir()" data-i18n="select">选择</button>
                            <button class="clear-btn" onclick="clearSourceDir()" data-i18n="clear">清除</button>
                        </div>
                    </div>
                </div>
            </div>
            
            <!-- 备份目录 -->
            <div class="card">
                <h2 data-i18n="backup_dirs">💾 备份目录（目标目录）</h2>
                <p style="color:#888; font-size:0.9em; margin-bottom:10px;" data-i18n="backup_dirs_desc">用于验证文件是否存在的目录，可添加多个</p>
                <div class="dir-picker">
                    <div class="dir-list" id="backupDirList">
                        <div class="empty-hint" data-i18n="backup_dirs_hint">点击下方按钮添加备份目录</div>
                    </div>
                    <button class="add-dir-btn" onclick="addDir('backup')" data-i18n="add_backup_dir">+ 添加备份目录</button>
                </div>
            </div>
        </div>
        
        <!-- 操作模式（两个模式共用） -->
        <div class="card">
            <h2 data-i18n="operation_mode">⚙️ 操作模式</h2>
            <div class="radio-group">
                <div class="radio-item">
                    <input type="radio" name="mode" id="dryrun" value="dryrun" checked>
                    <label for="dryrun" class="mode-safe" data-i18n="mode_dryrun">🔍 仅生成报告（Dry Run）</label>
                </div>
                <div class="radio-item">
                    <input type="radio" name="mode" id="trash" value="trash">
                    <label for="trash" data-i18n="mode_trash">🗑️ 移到废纸篓</label>
                </div>
                <div class="radio-item">
                    <input type="radio" name="mode" id="delete" value="delete">
                    <label for="delete" class="mode-warning" data-i18n="mode_delete">⚠️ 永久删除</label>
                </div>
            </div>
        </div>
        
        <!-- 控制按钮 -->
        <div class="card">
            <div class="btn-group">
                <button class="btn-primary" id="startBtn" onclick="startScan()" data-i18n="start_scan">🚀 开始扫描</button>
                <button class="btn-secondary" id="stopBtn" onclick="stopScan()" disabled data-i18n="stop">⏹️ 停止</button>
                <button class="btn-secondary" id="exportBtn" onclick="exportReport()" disabled data-i18n="export_report">💾 导出报告</button>
            </div>
            <div id="progress"></div>
            <div id="progressBar" style="display:none; margin-top:15px;">
                <div class="progress-text" id="progressText" data-i18n="preparing">准备中...</div>
                <div class="progress-bar-container">
                    <div class="progress-bar" id="progressBarInner"></div>
                </div>
            </div>
        </div>
        
        <!-- 日志 -->
        <div class="card">
            <h2 data-i18n="scan_log">📋 扫描日志</h2>
            <div id="log" data-i18n="ready">准备就绪，点击「开始扫描」</div>
        </div>
        
        <!-- 结果 -->
        <div id="results"></div>
    </div>
    
    <!-- 加载遮罩 -->
    <div class="loading-overlay hidden" id="loadingOverlay">
        <div class="loading-text" data-i18n="select_dir_dialog">📂 请在弹出的对话框中选择目录...</div>
    </div>
    
    <!-- 图片预览弹窗 -->
    <div class="preview-modal hidden" id="previewModal" onclick="closePreview()">
        <span class="close-hint" data-i18n="click_to_close">点击任意处关闭</span>
        <img id="previewImage" src="" alt="预览">
    </div>

    <script>
        // ============ 多语言支持 ============
        const i18n = {
            'zh-CN': {
                // 标题和Tab
                title: '🔍 文件整理工具',
                tab_duplicate: '🔍 查找重复文件',
                tab_backup: '✅ 验证备份完整性',
                
                // 文件类型
                file_types: '📁 文件类型',
                custom_ext_placeholder: '自定义扩展名（逗号分隔，如: .psd, .ai, .ts）',
                formats: '种格式',
                
                // 文件分类名
                cat_photos: '照片',
                cat_videos: '视频',
                cat_audio: '音频',
                cat_docs: '文档',
                cat_archives: '压缩包',
                
                // 扫描目录
                scan_dirs: '📂 扫描目录',
                scan_dirs_hint: '点击下方按钮添加要扫描的目录',
                add_dir: '+ 添加目录',
                remove: '移除',
                
                // 排除目录
                exclude_dirs: '🚫 排除目录（可选）',
                exclude_dirs_desc: '这些目录及其子目录会被跳过，不参与扫描',
                no_exclude_dirs: '无排除目录',
                add_exclude_dir: '+ 添加排除目录',
                
                // 保留策略
                keep_strategy: '🎯 保留策略',
                keep_oldest: '保留最早的',
                keep_newest: '保留最新的',
                keep_shortest: '保留路径最短的',
                keep_longest: '保留路径最长的',
                priority_dir_label: '优先保留此目录下的文件（可选）：',
                not_set: '未设置',
                select: '选择',
                clear: '清除',
                
                // 验证备份模式
                source_dir: '📂 待验证目录（源目录）',
                source_dir_desc: '要检查的目录，确认其中的文件是否都已备份',
                click_to_select: '点击右侧按钮选择目录',
                backup_dirs: '💾 备份目录（目标目录）',
                backup_dirs_desc: '用于验证文件是否存在的目录，可添加多个',
                backup_dirs_hint: '点击下方按钮添加备份目录',
                add_backup_dir: '+ 添加备份目录',
                
                // 操作模式
                operation_mode: '⚙️ 操作模式',
                mode_dryrun: '🔍 仅生成报告（Dry Run）',
                mode_trash: '🗑️ 移到废纸篓',
                mode_delete: '⚠️ 永久删除',
                
                // 控制按钮
                start_scan: '🚀 开始扫描',
                stop: '⏹️ 停止',
                export_report: '💾 导出报告',
                preparing: '准备中...',
                
                // 日志
                scan_log: '📋 扫描日志',
                ready: '准备就绪，点击「开始扫描」',
                select_dir_dialog: '📂 请在弹出的对话框中选择目录...',
                click_to_close: '点击任意处关闭',
                
                // 结果页面
                results: '📊 扫描结果',
                verify_results: '📊 验证结果',
                groups: '组重复',
                files: '个文件',
                can_release: '可释放',
                total_source: '源文件总数',
                backed_up: '✅ 已备份',
                not_backed_up: '⚠️ 未备份',
                backed_up_release: '✅ 已备份可释放',
                not_backed_up_size: '⚠️ 未备份占用',
                delete_all_backed: '🗑️ 删除所有 {0} 个已备份文件',
                release: '释放',
                group_n: '第 {0} 组',
                n_files: '{0} 个文件',
                size: '大小',
                status_keep: '✅ 保留',
                status_delete: '❌ 删除',
                can_delete: '可删除',
                please_keep: '请保留',
                backed_up_can_delete: '已备份 - 可删除',
                not_backed_check: '未备份 - 请检查',
                backup_location: '💾 备份于',
                delete_btn: '🗑️ 删除',
                delete_group_btn: '🗑️ 删除本组 {0} 个标记文件',
                deleted: '🗑️ 已删除',
                deleted_label: '已删除',
                prev_page: '⬅ 上一页',
                next_page: '下一页 ➡',
                page_info: '第 {0} / {1} 页（共 {2} 项）',
                page_info_short: '第 {0} / {1} 页',
                
                // 对话框和提示
                alert_select_type: '请至少选择一种文件类型！',
                alert_add_scan_dir: '请至少添加一个扫描目录！',
                alert_select_source: '请选择待验证的源目录！',
                alert_add_backup: '请至少添加一个备份目录！',
                confirm_delete_warning: '⚠️ 警告！\\n\\n你选择了「永久删除」模式！\\n删除的文件将无法恢复！\\n\\n确定要继续吗？',
                confirm_trash: '你选择了「移到废纸篓」模式。\\n\\n确定要继续吗？',
                confirm_delete_file: '确定要将此文件移到废纸篓吗？\\n\\n',
                confirm_delete_group: '确定要将本组 {0} 个文件移到废纸篓吗？',
                confirm_delete_all_backed: '确定要将所有 {0} 个已备份文件移到废纸篓吗？\\n\\n这些文件都已在备份目录中找到相同内容。',
                deleting: '⏳ 删除中...',
                deleting_progress: '⏳ 删除中... {0}/{1}',
                deleted_n_files: '✅ 已删除 {0}/{1} 个文件',
                deleted_all: '✅ 已删除全部 {0} 个文件',
                deleted_with_fail: '✅ 已删除 {0} 个，{1} 个失败',
                delete_failed: '删除失败: ',
                no_backed_files: '没有可删除的已备份文件',
                starting: '正在启动...',
                start_failed: '启动失败: '
            },
            
            'zh-TW': {
                title: '🔍 檔案整理工具',
                tab_duplicate: '🔍 尋找重複檔案',
                tab_backup: '✅ 驗證備份完整性',
                file_types: '📁 檔案類型',
                custom_ext_placeholder: '自訂副檔名（逗號分隔，如: .psd, .ai, .ts）',
                formats: '種格式',
                cat_photos: '照片',
                cat_videos: '影片',
                cat_audio: '音訊',
                cat_docs: '文件',
                cat_archives: '壓縮檔',
                scan_dirs: '📂 掃描目錄',
                scan_dirs_hint: '點擊下方按鈕添加要掃描的目錄',
                add_dir: '+ 添加目錄',
                remove: '移除',
                exclude_dirs: '🚫 排除目錄（可選）',
                exclude_dirs_desc: '這些目錄及其子目錄會被跳過，不參與掃描',
                no_exclude_dirs: '無排除目錄',
                add_exclude_dir: '+ 添加排除目錄',
                keep_strategy: '🎯 保留策略',
                keep_oldest: '保留最早的',
                keep_newest: '保留最新的',
                keep_shortest: '保留路徑最短的',
                keep_longest: '保留路徑最長的',
                priority_dir_label: '優先保留此目錄下的檔案（可選）：',
                not_set: '未設定',
                select: '選擇',
                clear: '清除',
                source_dir: '📂 待驗證目錄（來源目錄）',
                source_dir_desc: '要檢查的目錄，確認其中的檔案是否都已備份',
                click_to_select: '點擊右側按鈕選擇目錄',
                backup_dirs: '💾 備份目錄（目標目錄）',
                backup_dirs_desc: '用於驗證檔案是否存在的目錄，可添加多個',
                backup_dirs_hint: '點擊下方按鈕添加備份目錄',
                add_backup_dir: '+ 添加備份目錄',
                operation_mode: '⚙️ 操作模式',
                mode_dryrun: '🔍 僅生成報告（Dry Run）',
                mode_trash: '🗑️ 移到垃圾桶',
                mode_delete: '⚠️ 永久刪除',
                start_scan: '🚀 開始掃描',
                stop: '⏹️ 停止',
                export_report: '💾 匯出報告',
                preparing: '準備中...',
                scan_log: '📋 掃描日誌',
                ready: '準備就緒，點擊「開始掃描」',
                select_dir_dialog: '📂 請在彈出的對話框中選擇目錄...',
                click_to_close: '點擊任意處關閉',
                results: '📊 掃描結果',
                verify_results: '📊 驗證結果',
                groups: '組重複',
                files: '個檔案',
                can_release: '可釋放',
                total_source: '來源檔案總數',
                backed_up: '✅ 已備份',
                not_backed_up: '⚠️ 未備份',
                backed_up_release: '✅ 已備份可釋放',
                not_backed_up_size: '⚠️ 未備份佔用',
                delete_all_backed: '🗑️ 刪除所有 {0} 個已備份檔案',
                release: '釋放',
                group_n: '第 {0} 組',
                n_files: '{0} 個檔案',
                size: '大小',
                status_keep: '✅ 保留',
                status_delete: '❌ 刪除',
                can_delete: '可刪除',
                please_keep: '請保留',
                backed_up_can_delete: '已備份 - 可刪除',
                not_backed_check: '未備份 - 請檢查',
                backup_location: '💾 備份於',
                delete_btn: '🗑️ 刪除',
                delete_group_btn: '🗑️ 刪除本組 {0} 個標記檔案',
                deleted: '🗑️ 已刪除',
                deleted_label: '已刪除',
                prev_page: '⬅ 上一頁',
                next_page: '下一頁 ➡',
                page_info: '第 {0} / {1} 頁（共 {2} 項）',
                page_info_short: '第 {0} / {1} 頁',
                alert_select_type: '請至少選擇一種檔案類型！',
                alert_add_scan_dir: '請至少添加一個掃描目錄！',
                alert_select_source: '請選擇待驗證的來源目錄！',
                alert_add_backup: '請至少添加一個備份目錄！',
                confirm_delete_warning: '⚠️ 警告！\\n\\n你選擇了「永久刪除」模式！\\n刪除的檔案將無法恢復！\\n\\n確定要繼續嗎？',
                confirm_trash: '你選擇了「移到垃圾桶」模式。\\n\\n確定要繼續嗎？',
                confirm_delete_file: '確定要將此檔案移到垃圾桶嗎？\\n\\n',
                confirm_delete_group: '確定要將本組 {0} 個檔案移到垃圾桶嗎？',
                confirm_delete_all_backed: '確定要將所有 {0} 個已備份檔案移到垃圾桶嗎？\\n\\n這些檔案都已在備份目錄中找到相同內容。',
                deleting: '⏳ 刪除中...',
                deleting_progress: '⏳ 刪除中... {0}/{1}',
                deleted_n_files: '✅ 已刪除 {0}/{1} 個檔案',
                deleted_all: '✅ 已刪除全部 {0} 個檔案',
                deleted_with_fail: '✅ 已刪除 {0} 個，{1} 個失敗',
                delete_failed: '刪除失敗: ',
                no_backed_files: '沒有可刪除的已備份檔案',
                starting: '正在啟動...',
                start_failed: '啟動失敗: '
            },
            
            'en': {
                title: '🔍 File Organizer',
                tab_duplicate: '🔍 Find Duplicates',
                tab_backup: '✅ Verify Backup',
                file_types: '📁 File Types',
                custom_ext_placeholder: 'Custom extensions (comma separated, e.g.: .psd, .ai, .ts)',
                formats: 'formats',
                cat_photos: 'Photos',
                cat_videos: 'Videos',
                cat_audio: 'Audio',
                cat_docs: 'Documents',
                cat_archives: 'Archives',
                scan_dirs: '📂 Scan Directories',
                scan_dirs_hint: 'Click the button below to add directories to scan',
                add_dir: '+ Add Directory',
                remove: 'Remove',
                exclude_dirs: '🚫 Exclude Directories (Optional)',
                exclude_dirs_desc: 'These directories and subdirectories will be skipped',
                no_exclude_dirs: 'No excluded directories',
                add_exclude_dir: '+ Add Exclusion',
                keep_strategy: '🎯 Keep Strategy',
                keep_oldest: 'Keep oldest',
                keep_newest: 'Keep newest',
                keep_shortest: 'Keep shortest path',
                keep_longest: 'Keep longest path',
                priority_dir_label: 'Prioritize files in this directory (optional):',
                not_set: 'Not set',
                select: 'Select',
                clear: 'Clear',
                source_dir: '📂 Source Directory',
                source_dir_desc: 'Directory to verify if all files are backed up',
                click_to_select: 'Click button to select directory',
                backup_dirs: '💾 Backup Directories',
                backup_dirs_desc: 'Directories to check for existing files',
                backup_dirs_hint: 'Click the button below to add backup directories',
                add_backup_dir: '+ Add Backup Dir',
                operation_mode: '⚙️ Operation Mode',
                mode_dryrun: '🔍 Report Only (Dry Run)',
                mode_trash: '🗑️ Move to Trash',
                mode_delete: '⚠️ Permanently Delete',
                start_scan: '🚀 Start Scan',
                stop: '⏹️ Stop',
                export_report: '💾 Export Report',
                preparing: 'Preparing...',
                scan_log: '📋 Scan Log',
                ready: 'Ready. Click "Start Scan" to begin.',
                select_dir_dialog: '📂 Please select a directory in the dialog...',
                click_to_close: 'Click anywhere to close',
                results: '📊 Scan Results',
                verify_results: '📊 Verification Results',
                groups: 'duplicate groups',
                files: 'files',
                can_release: 'can be freed',
                total_source: 'Total source files',
                backed_up: '✅ Backed up',
                not_backed_up: '⚠️ Not backed up',
                backed_up_release: '✅ Backed up (freeable)',
                not_backed_up_size: '⚠️ Not backed up (used)',
                delete_all_backed: '🗑️ Delete all {0} backed up files',
                release: 'Free',
                group_n: 'Group {0}',
                n_files: '{0} files',
                size: 'Size',
                status_keep: '✅ Keep',
                status_delete: '❌ Delete',
                can_delete: 'Can delete',
                please_keep: 'Keep',
                backed_up_can_delete: 'Backed up - Safe to delete',
                not_backed_check: 'Not backed up - Please verify',
                backup_location: '💾 Backed up at',
                delete_btn: '🗑️ Delete',
                delete_group_btn: '🗑️ Delete {0} marked files',
                deleted: '🗑️ Deleted',
                deleted_label: 'Deleted',
                prev_page: '⬅ Previous',
                next_page: 'Next ➡',
                page_info: 'Page {0} / {1} ({2} items)',
                page_info_short: 'Page {0} / {1}',
                alert_select_type: 'Please select at least one file type!',
                alert_add_scan_dir: 'Please add at least one scan directory!',
                alert_select_source: 'Please select a source directory!',
                alert_add_backup: 'Please add at least one backup directory!',
                confirm_delete_warning: '⚠️ Warning!\\n\\nYou selected "Permanently Delete" mode!\\nDeleted files cannot be recovered!\\n\\nAre you sure you want to continue?',
                confirm_trash: 'You selected "Move to Trash" mode.\\n\\nAre you sure you want to continue?',
                confirm_delete_file: 'Are you sure you want to move this file to trash?\\n\\n',
                confirm_delete_group: 'Are you sure you want to move {0} files to trash?',
                confirm_delete_all_backed: 'Are you sure you want to move all {0} backed up files to trash?\\n\\nThese files have been verified to exist in backup directories.',
                deleting: '⏳ Deleting...',
                deleting_progress: '⏳ Deleting... {0}/{1}',
                deleted_n_files: '✅ Deleted {0}/{1} files',
                deleted_all: '✅ Deleted all {0} files',
                deleted_with_fail: '✅ Deleted {0}, {1} failed',
                delete_failed: 'Delete failed: ',
                no_backed_files: 'No backed up files to delete',
                starting: 'Starting...',
                start_failed: 'Failed to start: '
            },
            
            'ja': {
                title: '🔍 ファイル整理ツール',
                tab_duplicate: '🔍 重複ファイル検索',
                tab_backup: '✅ バックアップ検証',
                file_types: '📁 ファイルタイプ',
                custom_ext_placeholder: 'カスタム拡張子（カンマ区切り、例: .psd, .ai, .ts）',
                formats: '種類',
                cat_photos: '写真',
                cat_videos: '動画',
                cat_audio: 'オーディオ',
                cat_docs: 'ドキュメント',
                cat_archives: 'アーカイブ',
                scan_dirs: '📂 スキャンディレクトリ',
                scan_dirs_hint: '下のボタンをクリックしてスキャンするディレクトリを追加',
                add_dir: '+ ディレクトリ追加',
                remove: '削除',
                exclude_dirs: '🚫 除外ディレクトリ（任意）',
                exclude_dirs_desc: 'これらのディレクトリとサブディレクトリはスキップされます',
                no_exclude_dirs: '除外ディレクトリなし',
                add_exclude_dir: '+ 除外追加',
                keep_strategy: '🎯 保持戦略',
                keep_oldest: '最も古いものを保持',
                keep_newest: '最も新しいものを保持',
                keep_shortest: '最短パスを保持',
                keep_longest: '最長パスを保持',
                priority_dir_label: 'このディレクトリのファイルを優先（任意）：',
                not_set: '未設定',
                select: '選択',
                clear: 'クリア',
                source_dir: '📂 ソースディレクトリ',
                source_dir_desc: 'バックアップ済みか確認するディレクトリ',
                click_to_select: 'ボタンをクリックしてディレクトリを選択',
                backup_dirs: '💾 バックアップディレクトリ',
                backup_dirs_desc: 'ファイルの存在を確認するディレクトリ',
                backup_dirs_hint: '下のボタンをクリックしてバックアップディレクトリを追加',
                add_backup_dir: '+ バックアップ追加',
                operation_mode: '⚙️ 操作モード',
                mode_dryrun: '🔍 レポートのみ（Dry Run）',
                mode_trash: '🗑️ ゴミ箱に移動',
                mode_delete: '⚠️ 完全に削除',
                start_scan: '🚀 スキャン開始',
                stop: '⏹️ 停止',
                export_report: '💾 レポート出力',
                preparing: '準備中...',
                scan_log: '📋 スキャンログ',
                ready: '準備完了。「スキャン開始」をクリック。',
                select_dir_dialog: '📂 ダイアログでディレクトリを選択してください...',
                click_to_close: 'クリックして閉じる',
                results: '📊 スキャン結果',
                verify_results: '📊 検証結果',
                groups: '重複グループ',
                files: 'ファイル',
                can_release: '解放可能',
                total_source: 'ソースファイル合計',
                backed_up: '✅ バックアップ済み',
                not_backed_up: '⚠️ 未バックアップ',
                backed_up_release: '✅ バックアップ済み（解放可能）',
                not_backed_up_size: '⚠️ 未バックアップ（使用中）',
                delete_all_backed: '🗑️ バックアップ済み {0} ファイルをすべて削除',
                release: '解放',
                group_n: 'グループ {0}',
                n_files: '{0} ファイル',
                size: 'サイズ',
                status_keep: '✅ 保持',
                status_delete: '❌ 削除',
                can_delete: '削除可',
                please_keep: '保持',
                backed_up_can_delete: 'バックアップ済み - 削除可能',
                not_backed_check: '未バックアップ - 要確認',
                backup_location: '💾 バックアップ先',
                delete_btn: '🗑️ 削除',
                delete_group_btn: '🗑️ {0} ファイルを削除',
                deleted: '🗑️ 削除済み',
                deleted_label: '削除済み',
                prev_page: '⬅ 前へ',
                next_page: '次へ ➡',
                page_info: '{0} / {1} ページ（{2} 件）',
                page_info_short: '{0} / {1} ページ',
                alert_select_type: 'ファイルタイプを少なくとも1つ選択してください！',
                alert_add_scan_dir: 'スキャンディレクトリを少なくとも1つ追加してください！',
                alert_select_source: 'ソースディレクトリを選択してください！',
                alert_add_backup: 'バックアップディレクトリを少なくとも1つ追加してください！',
                confirm_delete_warning: '⚠️ 警告！\\n\\n「完全に削除」モードを選択しました！\\n削除されたファイルは復元できません！\\n\\n続行しますか？',
                confirm_trash: '「ゴミ箱に移動」モードを選択しました。\\n\\n続行しますか？',
                confirm_delete_file: 'このファイルをゴミ箱に移動しますか？\\n\\n',
                confirm_delete_group: '{0} ファイルをゴミ箱に移動しますか？',
                confirm_delete_all_backed: 'バックアップ済みの {0} ファイルをすべてゴミ箱に移動しますか？\\n\\nこれらのファイルはバックアップディレクトリに存在することが確認されています。',
                deleting: '⏳ 削除中...',
                deleting_progress: '⏳ 削除中... {0}/{1}',
                deleted_n_files: '✅ {0}/{1} ファイル削除済み',
                deleted_all: '✅ {0} ファイルすべて削除済み',
                deleted_with_fail: '✅ {0} 削除、{1} 失敗',
                delete_failed: '削除失敗: ',
                no_backed_files: '削除可能なバックアップ済みファイルがありません',
                starting: '開始中...',
                start_failed: '開始失敗: '
            },
            
            'es': {
                title: '🔍 Organizador de Archivos',
                tab_duplicate: '🔍 Buscar Duplicados',
                tab_backup: '✅ Verificar Respaldo',
                file_types: '📁 Tipos de Archivo',
                custom_ext_placeholder: 'Extensiones personalizadas (separadas por coma, ej: .psd, .ai, .ts)',
                formats: 'formatos',
                cat_photos: 'Fotos',
                cat_videos: 'Videos',
                cat_audio: 'Audio',
                cat_docs: 'Documentos',
                cat_archives: 'Archivos',
                scan_dirs: '📂 Directorios a Escanear',
                scan_dirs_hint: 'Haga clic en el botón para agregar directorios',
                add_dir: '+ Agregar Directorio',
                remove: 'Eliminar',
                exclude_dirs: '🚫 Excluir Directorios (Opcional)',
                exclude_dirs_desc: 'Estos directorios y subdirectorios serán omitidos',
                no_exclude_dirs: 'Sin directorios excluidos',
                add_exclude_dir: '+ Agregar Exclusión',
                keep_strategy: '🎯 Estrategia de Retención',
                keep_oldest: 'Mantener el más antiguo',
                keep_newest: 'Mantener el más reciente',
                keep_shortest: 'Mantener ruta más corta',
                keep_longest: 'Mantener ruta más larga',
                priority_dir_label: 'Priorizar archivos en este directorio (opcional):',
                not_set: 'No establecido',
                select: 'Seleccionar',
                clear: 'Limpiar',
                source_dir: '📂 Directorio de Origen',
                source_dir_desc: 'Directorio a verificar si está respaldado',
                click_to_select: 'Haga clic para seleccionar directorio',
                backup_dirs: '💾 Directorios de Respaldo',
                backup_dirs_desc: 'Directorios donde verificar archivos existentes',
                backup_dirs_hint: 'Haga clic para agregar directorios de respaldo',
                add_backup_dir: '+ Agregar Respaldo',
                operation_mode: '⚙️ Modo de Operación',
                mode_dryrun: '🔍 Solo Reporte (Dry Run)',
                mode_trash: '🗑️ Mover a Papelera',
                mode_delete: '⚠️ Eliminar Permanentemente',
                start_scan: '🚀 Iniciar Escaneo',
                stop: '⏹️ Detener',
                export_report: '💾 Exportar Reporte',
                preparing: 'Preparando...',
                scan_log: '📋 Registro de Escaneo',
                ready: 'Listo. Haga clic en "Iniciar Escaneo".',
                select_dir_dialog: '📂 Seleccione un directorio en el diálogo...',
                click_to_close: 'Clic en cualquier lugar para cerrar',
                results: '📊 Resultados del Escaneo',
                verify_results: '📊 Resultados de Verificación',
                groups: 'grupos duplicados',
                files: 'archivos',
                can_release: 'liberables',
                total_source: 'Total archivos origen',
                backed_up: '✅ Respaldados',
                not_backed_up: '⚠️ Sin respaldar',
                backed_up_release: '✅ Respaldados (liberables)',
                not_backed_up_size: '⚠️ Sin respaldar (usado)',
                delete_all_backed: '🗑️ Eliminar {0} archivos respaldados',
                release: 'Liberar',
                group_n: 'Grupo {0}',
                n_files: '{0} archivos',
                size: 'Tamaño',
                status_keep: '✅ Mantener',
                status_delete: '❌ Eliminar',
                can_delete: 'Eliminable',
                please_keep: 'Mantener',
                backed_up_can_delete: 'Respaldado - Seguro eliminar',
                not_backed_check: 'Sin respaldar - Verificar',
                backup_location: '💾 Respaldado en',
                delete_btn: '🗑️ Eliminar',
                delete_group_btn: '🗑️ Eliminar {0} archivos marcados',
                deleted: '🗑️ Eliminado',
                deleted_label: 'Eliminado',
                prev_page: '⬅ Anterior',
                next_page: 'Siguiente ➡',
                page_info: 'Página {0} / {1} ({2} elementos)',
                page_info_short: 'Página {0} / {1}',
                alert_select_type: '¡Seleccione al menos un tipo de archivo!',
                alert_add_scan_dir: '¡Agregue al menos un directorio para escanear!',
                alert_select_source: '¡Seleccione un directorio de origen!',
                alert_add_backup: '¡Agregue al menos un directorio de respaldo!',
                confirm_delete_warning: '⚠️ ¡Advertencia!\\n\\n¡Seleccionó el modo "Eliminar Permanentemente"!\\n¡Los archivos eliminados no se pueden recuperar!\\n\\n¿Está seguro de continuar?',
                confirm_trash: 'Seleccionó el modo "Mover a Papelera".\\n\\n¿Está seguro de continuar?',
                confirm_delete_file: '¿Está seguro de mover este archivo a la papelera?\\n\\n',
                confirm_delete_group: '¿Está seguro de mover {0} archivos a la papelera?',
                confirm_delete_all_backed: '¿Está seguro de mover {0} archivos respaldados a la papelera?\\n\\nEstos archivos existen en los directorios de respaldo.',
                deleting: '⏳ Eliminando...',
                deleting_progress: '⏳ Eliminando... {0}/{1}',
                deleted_n_files: '✅ Eliminados {0}/{1} archivos',
                deleted_all: '✅ Eliminados todos los {0} archivos',
                deleted_with_fail: '✅ Eliminados {0}, {1} fallidos',
                delete_failed: 'Error al eliminar: ',
                no_backed_files: 'No hay archivos respaldados para eliminar',
                starting: 'Iniciando...',
                start_failed: 'Error al iniciar: '
            },
            
            'fr': {
                title: '🔍 Organisateur de Fichiers',
                tab_duplicate: '🔍 Chercher les Doublons',
                tab_backup: '✅ Vérifier la Sauvegarde',
                file_types: '📁 Types de Fichiers',
                custom_ext_placeholder: 'Extensions personnalisées (séparées par virgule, ex: .psd, .ai, .ts)',
                formats: 'formats',
                cat_photos: 'Photos',
                cat_videos: 'Vidéos',
                cat_audio: 'Audio',
                cat_docs: 'Documents',
                cat_archives: 'Archives',
                scan_dirs: '📂 Répertoires à Analyser',
                scan_dirs_hint: 'Cliquez sur le bouton pour ajouter des répertoires',
                add_dir: '+ Ajouter Répertoire',
                remove: 'Supprimer',
                exclude_dirs: '🚫 Exclure Répertoires (Optionnel)',
                exclude_dirs_desc: 'Ces répertoires et sous-répertoires seront ignorés',
                no_exclude_dirs: 'Aucun répertoire exclu',
                add_exclude_dir: '+ Ajouter Exclusion',
                keep_strategy: '🎯 Stratégie de Conservation',
                keep_oldest: 'Garder le plus ancien',
                keep_newest: 'Garder le plus récent',
                keep_shortest: 'Garder le chemin le plus court',
                keep_longest: 'Garder le chemin le plus long',
                priority_dir_label: 'Prioriser les fichiers dans ce répertoire (optionnel):',
                not_set: 'Non défini',
                select: 'Sélectionner',
                clear: 'Effacer',
                source_dir: '📂 Répertoire Source',
                source_dir_desc: 'Répertoire à vérifier pour la sauvegarde',
                click_to_select: 'Cliquez pour sélectionner un répertoire',
                backup_dirs: '💾 Répertoires de Sauvegarde',
                backup_dirs_desc: 'Répertoires où vérifier les fichiers existants',
                backup_dirs_hint: 'Cliquez pour ajouter des répertoires de sauvegarde',
                add_backup_dir: '+ Ajouter Sauvegarde',
                operation_mode: '⚙️ Mode de Fonctionnement',
                mode_dryrun: '🔍 Rapport Seulement (Dry Run)',
                mode_trash: '🗑️ Déplacer vers Corbeille',
                mode_delete: '⚠️ Supprimer Définitivement',
                start_scan: '🚀 Démarrer l\\'Analyse',
                stop: '⏹️ Arrêter',
                export_report: '💾 Exporter Rapport',
                preparing: 'Préparation...',
                scan_log: '📋 Journal d\\'Analyse',
                ready: 'Prêt. Cliquez sur "Démarrer l\\'Analyse".',
                select_dir_dialog: '📂 Veuillez sélectionner un répertoire dans la boîte de dialogue...',
                click_to_close: 'Cliquez n\\'importe où pour fermer',
                results: '📊 Résultats de l\\'Analyse',
                verify_results: '📊 Résultats de Vérification',
                groups: 'groupes en double',
                files: 'fichiers',
                can_release: 'libérables',
                total_source: 'Total fichiers source',
                backed_up: '✅ Sauvegardés',
                not_backed_up: '⚠️ Non sauvegardés',
                backed_up_release: '✅ Sauvegardés (libérables)',
                not_backed_up_size: '⚠️ Non sauvegardés (utilisés)',
                delete_all_backed: '🗑️ Supprimer {0} fichiers sauvegardés',
                release: 'Libérer',
                group_n: 'Groupe {0}',
                n_files: '{0} fichiers',
                size: 'Taille',
                status_keep: '✅ Garder',
                status_delete: '❌ Supprimer',
                can_delete: 'Supprimable',
                please_keep: 'Garder',
                backed_up_can_delete: 'Sauvegardé - Suppression sûre',
                not_backed_check: 'Non sauvegardé - À vérifier',
                backup_location: '💾 Sauvegardé dans',
                delete_btn: '🗑️ Supprimer',
                delete_group_btn: '🗑️ Supprimer {0} fichiers marqués',
                deleted: '🗑️ Supprimé',
                deleted_label: 'Supprimé',
                prev_page: '⬅ Précédent',
                next_page: 'Suivant ➡',
                page_info: 'Page {0} / {1} ({2} éléments)',
                page_info_short: 'Page {0} / {1}',
                alert_select_type: 'Veuillez sélectionner au moins un type de fichier!',
                alert_add_scan_dir: 'Veuillez ajouter au moins un répertoire à analyser!',
                alert_select_source: 'Veuillez sélectionner un répertoire source!',
                alert_add_backup: 'Veuillez ajouter au moins un répertoire de sauvegarde!',
                confirm_delete_warning: '⚠️ Attention!\\n\\nVous avez sélectionné le mode "Supprimer Définitivement"!\\nLes fichiers supprimés ne peuvent pas être récupérés!\\n\\nÊtes-vous sûr de vouloir continuer?',
                confirm_trash: 'Vous avez sélectionné le mode "Déplacer vers Corbeille".\\n\\nÊtes-vous sûr de vouloir continuer?',
                confirm_delete_file: 'Êtes-vous sûr de vouloir déplacer ce fichier vers la corbeille?\\n\\n',
                confirm_delete_group: 'Êtes-vous sûr de vouloir déplacer {0} fichiers vers la corbeille?',
                confirm_delete_all_backed: 'Êtes-vous sûr de vouloir déplacer {0} fichiers sauvegardés vers la corbeille?\\n\\nCes fichiers existent dans les répertoires de sauvegarde.',
                deleting: '⏳ Suppression...',
                deleting_progress: '⏳ Suppression... {0}/{1}',
                deleted_n_files: '✅ {0}/{1} fichiers supprimés',
                deleted_all: '✅ Tous les {0} fichiers supprimés',
                deleted_with_fail: '✅ {0} supprimés, {1} échoués',
                delete_failed: 'Échec de suppression: ',
                no_backed_files: 'Aucun fichier sauvegardé à supprimer',
                starting: 'Démarrage...',
                start_failed: 'Échec du démarrage: '
            },
            
            'la': {
                title: '🔍 Ordinator Fasciculorum',
                tab_duplicate: '🔍 Quaerere Duplicata',
                tab_backup: '✅ Verificare Servata',
                file_types: '📁 Genera Fasciculorum',
                custom_ext_placeholder: 'Extensiones propriae (virgula separatae, ex: .psd, .ai, .ts)',
                formats: 'genera',
                cat_photos: 'Imagines',
                cat_videos: 'Videa',
                cat_audio: 'Audio',
                cat_docs: 'Documenta',
                cat_archives: 'Archiva',
                scan_dirs: '📂 Directoria Scrutanda',
                scan_dirs_hint: 'Preme bullam ad directoria addenda',
                add_dir: '+ Adde Directorium',
                remove: 'Remove',
                exclude_dirs: '🚫 Exclude Directoria (Optio)',
                exclude_dirs_desc: 'Haec directoria et subdirectoria praeteribuntur',
                no_exclude_dirs: 'Nulla directoria exclusa',
                add_exclude_dir: '+ Adde Exclusionem',
                keep_strategy: '🎯 Consilium Servandi',
                keep_oldest: 'Serva antiquissimum',
                keep_newest: 'Serva recentissimum',
                keep_shortest: 'Serva viam brevissimam',
                keep_longest: 'Serva viam longissimam',
                priority_dir_label: 'Praepone fasciculos in hoc directorio (optio):',
                not_set: 'Non statutum',
                select: 'Elige',
                clear: 'Purga',
                source_dir: '📂 Directorium Fontis',
                source_dir_desc: 'Directorium verificandum si servatum est',
                click_to_select: 'Preme ad eligendum directorium',
                backup_dirs: '💾 Directoria Servata',
                backup_dirs_desc: 'Directoria ubi fasciculi verificantur',
                backup_dirs_hint: 'Preme ad directoria servata addenda',
                add_backup_dir: '+ Adde Servatum',
                operation_mode: '⚙️ Modus Operandi',
                mode_dryrun: '🔍 Relatio Solum (Dry Run)',
                mode_trash: '🗑️ Move ad Quisquilias',
                mode_delete: '⚠️ Dele Perpetuo',
                start_scan: '🚀 Incipe Scrutinium',
                stop: '⏹️ Siste',
                export_report: '💾 Exporta Relationem',
                preparing: 'Parans...',
                scan_log: '📋 Acta Scrutinii',
                ready: 'Paratum. Preme "Incipe Scrutinium".',
                select_dir_dialog: '📂 Quaeso elige directorium in dialogo...',
                click_to_close: 'Preme ubicumque ad claudendum',
                results: '📊 Eventus Scrutinii',
                verify_results: '📊 Eventus Verificationis',
                groups: 'greges duplicati',
                files: 'fasciculi',
                can_release: 'liberabiles',
                total_source: 'Summa fasciculorum fontis',
                backed_up: '✅ Servati',
                not_backed_up: '⚠️ Non servati',
                backed_up_release: '✅ Servati (liberabiles)',
                not_backed_up_size: '⚠️ Non servati (in usu)',
                delete_all_backed: '🗑️ Dele omnes {0} fasciculos servatos',
                release: 'Libera',
                group_n: 'Grex {0}',
                n_files: '{0} fasciculi',
                size: 'Magnitudo',
                status_keep: '✅ Serva',
                status_delete: '❌ Dele',
                can_delete: 'Delebilis',
                please_keep: 'Serva',
                backed_up_can_delete: 'Servatum - Tutum delere',
                not_backed_check: 'Non servatum - Verifica',
                backup_location: '💾 Servatum in',
                delete_btn: '🗑️ Dele',
                delete_group_btn: '🗑️ Dele {0} fasciculos notatos',
                deleted: '🗑️ Deletum',
                deleted_label: 'Deletum',
                prev_page: '⬅ Prior',
                next_page: 'Proximus ➡',
                page_info: 'Pagina {0} / {1} ({2} res)',
                page_info_short: 'Pagina {0} / {1}',
                alert_select_type: 'Quaeso elige saltem unum genus fasciculi!',
                alert_add_scan_dir: 'Quaeso adde saltem unum directorium scrutandum!',
                alert_select_source: 'Quaeso elige directorium fontis!',
                alert_add_backup: 'Quaeso adde saltem unum directorium servatum!',
                confirm_delete_warning: '⚠️ Monitum!\\n\\nElegisti modum "Dele Perpetuo"!\\nFasciculi deleti recuperari non possunt!\\n\\nCertusne es te procedere velle?',
                confirm_trash: 'Elegisti modum "Move ad Quisquilias".\\n\\nCertusne es te procedere velle?',
                confirm_delete_file: 'Certusne es te hunc fasciculum ad quisquilias movere velle?\\n\\n',
                confirm_delete_group: 'Certusne es te {0} fasciculos ad quisquilias movere velle?',
                confirm_delete_all_backed: 'Certusne es te omnes {0} fasciculos servatos ad quisquilias movere velle?\\n\\nHi fasciculi in directoriis servatis exsistunt.',
                deleting: '⏳ Delens...',
                deleting_progress: '⏳ Delens... {0}/{1}',
                deleted_n_files: '✅ {0}/{1} fasciculi deleti',
                deleted_all: '✅ Omnes {0} fasciculi deleti',
                deleted_with_fail: '✅ {0} deleti, {1} defecerunt',
                delete_failed: 'Deletio defecit: ',
                no_backed_files: 'Nulli fasciculi servati delendi',
                starting: 'Incipiens...',
                start_failed: 'Inceptio defecit: '
            }
        };
        
        // 当前语言
        let currentLang = 'zh-CN';
        
        // 语言到分类名的映射
        const categoryNames = {
            'zh-CN': {'照片': 'cat_photos', '视频': 'cat_videos', '音频': 'cat_audio', '文档': 'cat_docs', '压缩包': 'cat_archives'},
            'zh-TW': {'照片': 'cat_photos', '视频': 'cat_videos', '音频': 'cat_audio', '文档': 'cat_docs', '压缩包': 'cat_archives'},
            'en': {'照片': 'cat_photos', '视频': 'cat_videos', '音频': 'cat_audio', '文档': 'cat_docs', '压缩包': 'cat_archives'},
            'ja': {'照片': 'cat_photos', '视频': 'cat_videos', '音频': 'cat_audio', '文档': 'cat_docs', '压缩包': 'cat_archives'},
            'es': {'照片': 'cat_photos', '视频': 'cat_videos', '音频': 'cat_audio', '文档': 'cat_docs', '压缩包': 'cat_archives'},
            'fr': {'照片': 'cat_photos', '视频': 'cat_videos', '音频': 'cat_audio', '文档': 'cat_docs', '压缩包': 'cat_archives'},
            'la': {'照片': 'cat_photos', '视频': 'cat_videos', '音频': 'cat_audio', '文档': 'cat_docs', '压缩包': 'cat_archives'}
        };
        
        // 获取翻译文本
        function t(key, ...args) {
            let text = i18n[currentLang][key] || i18n['en'][key] || key;
            // 替换占位符 {0}, {1}, ...
            args.forEach((arg, i) => {
                text = text.replace(new RegExp('\\\\{' + i + '\\\\}', 'g'), arg);
            });
            return text;
        }
        
        // 应用翻译到页面
        function applyTranslations() {
            document.querySelectorAll('[data-i18n]').forEach(el => {
                const key = el.getAttribute('data-i18n');
                if (i18n[currentLang][key]) {
                    el.textContent = i18n[currentLang][key];
                }
            });
            document.querySelectorAll('[data-i18n-placeholder]').forEach(el => {
                const key = el.getAttribute('data-i18n-placeholder');
                if (i18n[currentLang][key]) {
                    el.placeholder = i18n[currentLang][key];
                }
            });
            // 重新渲染文件类型（因为分类名需要翻译）
            initFileTypes();
            // 重新渲染目录列表
            renderScanDirs();
            renderExcludeDirs();
            renderBackupDirs();
        }
        
        // 切换语言
        function changeLanguage(lang) {
            currentLang = lang;
            localStorage.setItem('preferredLang', lang);
            applyTranslations();
        }
        
        // 检测系统语言
        function detectLanguage() {
            const saved = localStorage.getItem('preferredLang');
            if (saved && i18n[saved]) {
                return saved;
            }
            const browserLang = navigator.language || navigator.userLanguage;
            if (i18n[browserLang]) {
                return browserLang;
            }
            // 尝试匹配语言前缀
            const prefix = browserLang.split('-')[0];
            for (const lang in i18n) {
                if (lang.startsWith(prefix)) {
                    return lang;
                }
            }
            return 'en';
        }
        
        const fileCategories = ''' + file_categories_json + ''';
        const defaultCheckedCategories = ['照片', '视频'];
        
        // 当前模式
        let currentMode = 'duplicate';
        
        // 查找重复模式的数据
        let scanDirs = [];
        let excludeDirs = [];
        let priorityDir = '';
        
        // 验证备份模式的数据
        let sourceDir = '';
        let backupDirs = [];
        
        // Tab 切换
        function switchTab(mode) {
            currentMode = mode;
            
            // 更新 tab 样式
            document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
            document.querySelector(`.tab:nth-child(${mode === 'duplicate' ? 1 : 2})`).classList.add('active');
            
            // 切换内容显示
            document.getElementById('duplicateMode').classList.toggle('active', mode === 'duplicate');
            document.getElementById('backupMode').classList.toggle('active', mode === 'backup');
            
            // 清空之前的结果
            document.getElementById('results').innerHTML = '';
            document.getElementById('log').textContent = t('ready');
        }
        
        // 构建文件类型UI
        function initFileTypes() {
            const fileTypesDiv = document.getElementById('fileTypes');
            if (!fileTypesDiv) return;
            
            fileTypesDiv.innerHTML = ''; // 清空以支持重新渲染
            
            for (const [category, extensions] of Object.entries(fileCategories)) {
                const section = document.createElement('div');
                section.className = 'category-section';
                const isDefaultChecked = defaultCheckedCategories.includes(category);
                
                // 获取翻译后的分类名
                const catKey = categoryNames[currentLang][category] || category;
                const translatedCat = t(catKey) || category;
                
                section.innerHTML = `
                    <div class="category-header">
                        <input type="checkbox" id="cat_${category}" 
                               onchange="toggleCategory('${category}')"
                               ${isDefaultChecked ? 'checked' : ''}>
                        <label for="cat_${category}">${translatedCat}</label>
                        <small>${extensions.length} ${t('formats')}</small>
                    </div>
                    <div class="ext-grid" id="grid_${category}"></div>
                `;
                
                fileTypesDiv.appendChild(section);
                
                const grid = document.getElementById(`grid_${category}`);
                extensions.forEach(ext => {
                    const item = document.createElement('div');
                    item.className = 'ext-item';
                    const extId = `ext_${ext.replace('.', '')}`;
                    item.innerHTML = `
                        <input type="checkbox" id="${extId}" value="${ext}" 
                               data-category="${category}"
                               onchange="updateCategoryCheckbox('${category}')"
                               ${isDefaultChecked ? 'checked' : ''}>
                        <label for="${extId}">${ext}</label>
                    `;
                    grid.appendChild(item);
                });
            }
        }
        
        // 页面加载完成后初始化
        document.addEventListener('DOMContentLoaded', function() {
            // 检测并设置语言
            currentLang = detectLanguage();
            document.getElementById('langSelect').value = currentLang;
            applyTranslations();
        });
        
        // 折叠/展开面板
        function toggleCollapse(header) {
            header.classList.toggle('collapsed');
            const content = header.nextElementSibling;
            if (content.classList.contains('collapsed')) {
                content.style.maxHeight = content.scrollHeight + 'px';
                content.classList.remove('collapsed');
            } else {
                content.style.maxHeight = content.scrollHeight + 'px';
                // 触发重排后再设置为0
                setTimeout(() => {
                    content.classList.add('collapsed');
                }, 10);
            }
        }
        
        function toggleCategory(category) {
            const masterCheckbox = document.getElementById(`cat_${category}`);
            const checkboxes = document.querySelectorAll(`input[data-category="${category}"]`);
            checkboxes.forEach(cb => cb.checked = masterCheckbox.checked);
        }
        
        function updateCategoryCheckbox(category) {
            const masterCheckbox = document.getElementById(`cat_${category}`);
            const checkboxes = document.querySelectorAll(`input[data-category="${category}"]`);
            const checkedCount = Array.from(checkboxes).filter(cb => cb.checked).length;
            
            masterCheckbox.checked = checkedCount === checkboxes.length;
            masterCheckbox.indeterminate = checkedCount > 0 && checkedCount < checkboxes.length;
        }
        
        // 目录操作通用函数
        function renderDirList(listId, dirs, emptyTextKey) {
            const listEl = document.getElementById(listId);
            if (dirs.length === 0) {
                listEl.innerHTML = `<div class="empty-hint">${t(emptyTextKey)}</div>`;
            } else {
                listEl.innerHTML = dirs.map((dir, i) => `
                    <div class="dir-item">
                        <span class="path">${dir}</span>
                        <button class="remove-btn" onclick="removeDir('${listId}', ${i})">${t('remove')}</button>
                    </div>
                `).join('');
            }
        }
        
        function renderScanDirs() {
            renderDirList('scanDirList', scanDirs, 'scan_dirs_hint');
        }
        
        function renderExcludeDirs() {
            renderDirList('excludeDirList', excludeDirs, 'no_exclude_dirs');
        }
        
        function renderBackupDirs() {
            renderDirList('backupDirList', backupDirs, 'backup_dirs_hint');
        }
        
        async function addDir(type) {
            document.getElementById('loadingOverlay').classList.remove('hidden');
            try {
                const resp = await fetch('/pick-dir', { method: 'POST' });
                const data = await resp.json();
                if (data.path) {
                    if (type === 'scan' && !scanDirs.includes(data.path)) {
                        scanDirs.push(data.path);
                        renderScanDirs();
                    } else if (type === 'exclude' && !excludeDirs.includes(data.path)) {
                        excludeDirs.push(data.path);
                        renderExcludeDirs();
                    } else if (type === 'backup' && !backupDirs.includes(data.path)) {
                        backupDirs.push(data.path);
                        renderBackupDirs();
                    }
                }
            } catch (e) {
                console.error('Failed to select directory:', e);
            }
            document.getElementById('loadingOverlay').classList.add('hidden');
        }
        
        function removeDir(listId, index) {
            if (listId === 'scanDirList') {
                scanDirs.splice(index, 1);
                renderScanDirs();
            } else if (listId === 'excludeDirList') {
                excludeDirs.splice(index, 1);
                renderExcludeDirs();
            } else if (listId === 'backupDirList') {
                backupDirs.splice(index, 1);
                renderBackupDirs();
            }
        }
        
        // 源目录（验证备份模式）
        async function selectSourceDir() {
            document.getElementById('loadingOverlay').classList.remove('hidden');
            try {
                const resp = await fetch('/pick-dir', { method: 'POST' });
                const data = await resp.json();
                if (data.path) {
                    sourceDir = data.path;
                    const pathEl = document.getElementById('sourceDirPath');
                    pathEl.textContent = sourceDir;
                    pathEl.classList.remove('empty');
                }
            } catch (e) {
                console.error('Failed to select directory:', e);
            }
            document.getElementById('loadingOverlay').classList.add('hidden');
        }
        
        function clearSourceDir() {
            sourceDir = '';
            const pathEl = document.getElementById('sourceDirPath');
            pathEl.textContent = t('click_to_select');
            pathEl.classList.add('empty');
        }
        
        async function selectPriorityDir() {
            document.getElementById('loadingOverlay').classList.remove('hidden');
            try {
                const resp = await fetch('/pick-dir', { method: 'POST' });
                const data = await resp.json();
                if (data.path) {
                    priorityDir = data.path;
                    const pathEl = document.getElementById('priorityDirPath');
                    pathEl.textContent = priorityDir;
                    pathEl.classList.remove('empty');
                }
            } catch (e) {
                console.error('Failed to select directory:', e);
            }
            document.getElementById('loadingOverlay').classList.add('hidden');
        }
        
        function clearPriorityDir() {
            priorityDir = '';
            const pathEl = document.getElementById('priorityDirPath');
            pathEl.textContent = t('not_set');
            pathEl.classList.add('empty');
        }
        
        let pollInterval = null;
        
        async function startScan() {
            const selectedExtensions = [];
            document.querySelectorAll('.ext-grid input:checked').forEach(cb => {
                selectedExtensions.push(cb.value);
            });
            
            const customExt = document.getElementById('customExt').value;
            const mode = document.querySelector('input[name="mode"]:checked').value;
            
            if (selectedExtensions.length === 0 && !customExt) {
                alert(t('alert_select_type'));
                return;
            }
            
            // 根据当前模式验证输入
            if (currentMode === 'duplicate') {
                if (scanDirs.length === 0) {
                    alert(t('alert_add_scan_dir'));
                    return;
                }
            } else {
                if (!sourceDir) {
                    alert(t('alert_select_source'));
                    return;
                }
                if (backupDirs.length === 0) {
                    alert(t('alert_add_backup'));
                    return;
                }
            }
            
            if (mode === 'delete') {
                if (!confirm(t('confirm_delete_warning'))) {
                    return;
                }
            } else if (mode === 'trash') {
                if (!confirm(t('confirm_trash'))) {
                    return;
                }
            }
            
            document.getElementById('startBtn').disabled = true;
            document.getElementById('stopBtn').disabled = false;
            document.getElementById('exportBtn').disabled = true;
            document.getElementById('progress').style.display = 'block';
            document.getElementById('progress').textContent = t('starting');
            document.getElementById('log').textContent = '';
            document.getElementById('results').innerHTML = '';
            
            // 构建请求参数
            const params = {
                scanMode: currentMode,
                extensions: selectedExtensions,
                customExt,
                mode
            };
            
            if (currentMode === 'duplicate') {
                params.scanDirs = scanDirs;
                params.excludeDirs = excludeDirs;
                params.strategy = document.querySelector('input[name="strategy"]:checked').value;
                params.priorityDir = priorityDir;
            } else {
                params.sourceDir = sourceDir;
                params.backupDirs = backupDirs;
            }
            
            try {
                await fetch('/start', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify(params)
                });
                
                pollInterval = setInterval(pollStatus, 500);
            } catch (e) {
                alert(t('start_failed') + e);
                resetUI();
            }
        }
        
        async function pollStatus() {
            try {
                const resp = await fetch('/status');
                const data = await resp.json();
                
                document.getElementById('progress').textContent = data.progress;
                document.getElementById('log').textContent = data.log.join('\\n');
                document.getElementById('log').scrollTop = document.getElementById('log').scrollHeight;
                
                // 更新进度条
                if (data.progress && (data.progress.includes('Hash') || data.progress.includes('hash'))) {
                    document.getElementById('progressBar').style.display = 'block';
                    document.getElementById('progressText').textContent = data.progress + ' (' + data.progress_percent + '%)';
                    document.getElementById('progressBarInner').style.width = data.progress_percent + '%';
                } else {
                    document.getElementById('progressBar').style.display = 'none';
                }
                
                if (!data.running) {
                    clearInterval(pollInterval);
                    resetUI();
                    if (data.duplicates && data.duplicates.length > 0) {
                        showResults(data);
                    }
                }
            } catch (e) {
                console.error('Poll error:', e);
            }
        }
        
        async function stopScan() {
            await fetch('/stop', {method: 'POST'});
        }
        
        function resetUI() {
            document.getElementById('startBtn').disabled = false;
            document.getElementById('stopBtn').disabled = true;
            document.getElementById('exportBtn').disabled = false;
            document.getElementById('progressBar').style.display = 'none';
        }
        
        // 分页相关
        let currentPage = 1;
        const itemsPerPage = 20;
        let allDuplicates = [];
        let lastStats = {};
        let lastScanMode = 'duplicate';
        
        function showResults(data) {
            allDuplicates = data.duplicates;
            lastStats = data.stats;
            lastScanMode = data.scan_mode || 'duplicate';
            currentPage = 1;
            renderResults();
        }
        
        function renderResults() {
            const resultsDiv = document.getElementById('results');
            
            // 图片扩展名
            const imageExts = ['.jpg', '.jpeg', '.png', '.gif', '.bmp', '.tiff', '.tif', '.heic', '.heif', '.webp'];
            const videoExts = ['.mp4', '.mov', '.avi', '.mkv', '.wmv', '.flv', '.webm', '.m4v'];
            
            function getFileExt(path) {
                const match = path.match(/\\.[^.]+$/);
                return match ? match[0].toLowerCase() : '';
            }
            
            function isImage(path) {
                return imageExts.includes(getFileExt(path));
            }
            
            function getFileIcon(path) {
                const ext = getFileExt(path);
                if (videoExts.includes(ext)) return '🎬';
                if (['.mp3', '.wav', '.flac', '.aac', '.m4a'].includes(ext)) return '🎵';
                if (['.pdf', '.doc', '.docx', '.xls', '.xlsx'].includes(ext)) return '📄';
                if (['.zip', '.rar', '.7z', '.tar', '.gz'].includes(ext)) return '📦';
                return '📄';
            }
            
            const totalPages = Math.ceil(allDuplicates.length / itemsPerPage);
            const startIdx = (currentPage - 1) * itemsPerPage;
            const endIdx = Math.min(startIdx + itemsPerPage, allDuplicates.length);
            const pageItems = allDuplicates.slice(startIdx, endIdx);
            
            let html = '<div class="card"><h2>📊 ';
            
            // 根据模式显示不同的统计
            if (lastScanMode === 'backup') {
                html += t('verify_results') + '</h2>';
                html += `
                    <div class="stats">
                        <div class="stat-item">
                            <div class="stat-value">${lastStats.total || 0}</div>
                            <div class="stat-label">${t('total_source')}</div>
                        </div>
                        <div class="stat-item">
                            <div class="stat-value" style="color:#51cf66">${lastStats.backed_up || 0}</div>
                            <div class="stat-label">${t('backed_up')}</div>
                        </div>
                        <div class="stat-item">
                            <div class="stat-value" style="color:#ff6b6b">${lastStats.not_backed_up || 0}</div>
                            <div class="stat-label">${t('not_backed_up')}</div>
                        </div>
                    </div>
                    <div style="display:flex; gap:20px; margin-bottom:15px; color:#888; font-size:0.9em;">
                        <span>${t('backed_up_release')}: ${lastStats.backed_up_size || '0 B'}</span>
                        <span>${t('not_backed_up_size')}: ${lastStats.not_backed_up_size || '0 B'}</span>
                    </div>
                `;
                
                // 一键删除所有已备份文件按钮
                if ((lastStats.backed_up || 0) > 0) {
                    html += `
                        <div style="margin-bottom: 20px; padding: 15px; background: rgba(81,207,102,0.1); border-radius: 8px; border: 1px solid rgba(81,207,102,0.3);">
                            <div style="display: flex; align-items: center; gap: 15px; flex-wrap: wrap;">
                                <button class="group-delete-btn" id="deleteAllBackedUp" onclick="deleteAllBackedUpFiles()" style="background: rgba(81,207,102,0.2); border-color: rgba(81,207,102,0.5); color: #51cf66;">
                                    ${t('delete_all_backed', lastStats.backed_up)}
                                </button>
                                <span style="color:#888; font-size:0.9em;">${t('release')} ${lastStats.backed_up_size || '0 B'}</span>
                            </div>
                        </div>
                    `;
                }
            } else {
                html += t('results') + '</h2>';
                html += `
                    <div class="stats">
                        <div class="stat-item">
                            <div class="stat-value">${lastStats.groups || 0}</div>
                            <div class="stat-label">${t('groups')}</div>
                        </div>
                        <div class="stat-item">
                            <div class="stat-value">${lastStats.files || 0}</div>
                            <div class="stat-label">${t('files')}</div>
                        </div>
                        <div class="stat-item">
                            <div class="stat-value">${lastStats.wasted || '0 B'}</div>
                            <div class="stat-label">${t('can_release')}</div>
                        </div>
                    </div>
                `;
            }
            
            if (totalPages > 1) {
                html += `
                    <div class="pagination">
                        <button class="btn-secondary" onclick="prevPage()" ${currentPage === 1 ? 'disabled' : ''}>${t('prev_page')}</button>
                        <span class="page-info">${t('page_info', currentPage, totalPages, allDuplicates.length)}</span>
                        <button class="btn-secondary" onclick="nextPage()" ${currentPage === totalPages ? 'disabled' : ''}>${t('next_page')}</button>
                    </div>
                `;
            }
            
            pageItems.forEach((group, i) => {
                const globalIdx = startIdx + i;
                const groupId = `group_${globalIdx}`;
                
                // 验证备份模式的显示
                if (lastScanMode === 'backup') {
                    const isBackedUp = group.type === 'backed_up';
                    const statusIcon = isBackedUp ? '✅' : '⚠️';
                    const statusText = isBackedUp ? t('backed_up_can_delete') : t('not_backed_check');
                    const borderColor = isBackedUp ? '#51cf66' : '#ff6b6b';
                    
                    html += `
                        <div class="dup-group" id="${groupId}" style="border-left-color: ${borderColor}">
                            <div class="dup-header">
                                <span>${statusIcon} ${statusText}</span>
                                <span>${t('size')}: ${group.size}</span>
                            </div>
                    `;
                    
                    group.files.forEach((file, fileIdx) => {
                        const fileId = `file_${globalIdx}_${fileIdx}`;
                        const escapedPath = file.path.replace(/'/g, "\\\\'").replace(/"/g, '\\\\"');
                        
                        let thumbHtml = '';
                        if (isImage(file.path)) {
                            thumbHtml = `<img class="thumbnail" src="/thumb?path=${encodeURIComponent(file.path)}" 
                                             onclick="showPreview('${escapedPath}')" 
                                             onerror="this.outerHTML='<div class=\\'no-thumb\\'>🖼</div>'"
                                             loading="lazy"
                                             title="${t('click_to_close')}">`;
                        } else {
                            thumbHtml = `<div class="no-thumb">${getFileIcon(file.path)}</div>`;
                        }
                        
                        html += `
                            <div class="dup-file ${isBackedUp ? 'delete' : 'keep'}" id="${fileId}">
                                ${thumbHtml}
                                <span class="status" id="status_${fileId}">${isBackedUp ? t('can_delete') : t('please_keep')}</span>
                                <span class="path" onclick="openInFinder('${escapedPath}')" title="${t('click_to_close')}">${file.path}</span>
                                <span class="mtime">${file.mtime}</span>
                                ${isBackedUp ? `<button class="delete-btn" id="btn_${fileId}" onclick="deleteFile('${escapedPath}', '${fileId}')">${t('delete_btn')}</button>` : ''}
                            </div>
                        `;
                        
                        // 显示备份位置
                        if (isBackedUp && group.backup_path) {
                            html += `<div style="padding: 5px 12px 10px 82px; color: #888; font-size: 0.8em;">${t('backup_location')}: ${group.backup_path}</div>`;
                        }
                    });
                    
                    html += '</div>';
                } else {
                    // 原有的重复文件模式显示
                    html += `
                        <div class="dup-group" id="${groupId}">
                            <div class="dup-header">
                                <span>${t('group_n', globalIdx + 1)} · ${t('n_files', group.files.length)}</span>
                                <span>${t('size')}: ${group.size}</span>
                            </div>
                    `;
                    group.files.forEach((file, fileIdx) => {
                        const cls = file.keep ? 'keep' : 'delete';
                        const status = file.keep ? t('status_keep') : t('status_delete');
                        const escapedPath = file.path.replace(/'/g, "\\\\'").replace(/"/g, '\\\\"');
                        const fileId = `file_${globalIdx}_${fileIdx}`;
                        
                        let thumbHtml = '';
                        if (isImage(file.path)) {
                            thumbHtml = `<img class="thumbnail" src="/thumb?path=${encodeURIComponent(file.path)}" 
                                             onclick="showPreview('${escapedPath}')" 
                                             onerror="this.outerHTML='<div class=\\'no-thumb\\'>🖼</div>'"
                                             loading="lazy"
                                             title="${t('click_to_close')}">`;
                        } else {
                            thumbHtml = `<div class="no-thumb">${getFileIcon(file.path)}</div>`;
                        }
                        
                        let actionHtml = '';
                        if (!file.keep) {
                            actionHtml = `<button class="delete-btn" id="btn_${fileId}" onclick="deleteFile('${escapedPath}', '${fileId}')">${t('delete_btn')}</button>`;
                        }
                        
                        html += `
                            <div class="dup-file ${cls}" id="${fileId}">
                                ${thumbHtml}
                                <span class="status" id="status_${fileId}">${status}</span>
                                <span class="path" onclick="openInFinder('${escapedPath}')" title="${t('click_to_close')}">${file.path}</span>
                                <span class="mtime">${file.mtime}</span>
                                ${actionHtml}
                            </div>
                        `;
                    });
                    
                    const deleteFiles = group.files.filter(f => !f.keep);
                    if (deleteFiles.length > 0) {
                        const filesJson = JSON.stringify(deleteFiles.map(f => f.path)).replace(/'/g, "\\\\'").replace(/"/g, '&quot;');
                        html += `
                            <div class="group-actions">
                                <button class="group-delete-btn" id="groupbtn_${globalIdx}" onclick="deleteGroup(${globalIdx}, '${filesJson}')">
                                    ${t('delete_group_btn', deleteFiles.length)}
                                </button>
                                <span style="color:#888; font-size:0.85em; line-height:2;">${t('release')} ${group.size}</span>
                            </div>
                        `;
                    }
                    
                    html += '</div>';
                }
            });
            
            if (totalPages > 1) {
                html += `
                    <div class="pagination">
                        <button class="btn-secondary" onclick="prevPage()" ${currentPage === 1 ? 'disabled' : ''}>${t('prev_page')}</button>
                        <span class="page-info">${t('page_info_short', currentPage, totalPages)}</span>
                        <button class="btn-secondary" onclick="nextPage()" ${currentPage === totalPages ? 'disabled' : ''}>${t('next_page')}</button>
                    </div>
                `;
            }
            
            html += '</div>';
            resultsDiv.innerHTML = html;
            resultsDiv.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }
        
        function prevPage() {
            if (currentPage > 1) {
                currentPage--;
                renderResults();
            }
        }
        
        function nextPage() {
            const totalPages = Math.ceil(allDuplicates.length / itemsPerPage);
            if (currentPage < totalPages) {
                currentPage++;
                renderResults();
            }
        }
        
        async function openInFinder(path) {
            try {
                await fetch('/open-in-finder', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({path: path})
                });
            } catch (e) {
                console.error('打开文件失败:', e);
            }
        }
        
        function showPreview(path) {
            event.stopPropagation();
            document.getElementById('previewImage').src = '/file?path=' + encodeURIComponent(path);
            document.getElementById('previewModal').classList.remove('hidden');
        }
        
        function closePreview() {
            document.getElementById('previewModal').classList.add('hidden');
        }
        
        async function deleteFile(path, fileId, silent = false) {
            if (!silent && !confirm(t('confirm_delete_file') + path)) {
                return false;
            }
            
            const btn = document.getElementById('btn_' + fileId);
            if (btn) btn.disabled = true;
            
            try {
                const resp = await fetch('/delete-file', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({path: path})
                });
                const result = await resp.json();
                
                if (result.success) {
                    // 更新UI显示已删除
                    const fileEl = document.getElementById(fileId);
                    if (fileEl) {
                        fileEl.style.opacity = '0.4';
                        const statusEl = document.getElementById('status_' + fileId);
                        if (statusEl) statusEl.textContent = t('deleted');
                        if (btn) btn.outerHTML = `<span class="deleted-label">${t('deleted_label')}</span>`;
                    }
                    return true;
                } else {
                    alert(t('delete_failed') + (result.error || ''));
                    if (btn) btn.disabled = false;
                    return false;
                }
            } catch (e) {
                alert(t('delete_failed') + e);
                if (btn) btn.disabled = false;
                return false;
            }
        }
        
        async function deleteGroup(groupIdx, filesJson) {
            const files = JSON.parse(filesJson.replace(/&quot;/g, '"'));
            
            if (!confirm(t('confirm_delete_group', files.length))) {
                return;
            }
            
            const groupBtn = document.getElementById('groupbtn_' + groupIdx);
            if (groupBtn) {
                groupBtn.disabled = true;
                groupBtn.textContent = t('deleting');
            }
            
            let successCount = 0;
            for (let i = 0; i < files.length; i++) {
                const fileId = `file_${groupIdx}_${i + 1}`; // +1 因为第一个是保留的
                // 查找正确的fileId
                const path = files[i];
                
                try {
                    const resp = await fetch('/delete-file', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({path: path})
                    });
                    const result = await resp.json();
                    
                    if (result.success) {
                        successCount++;
                        // 更新对应的UI元素
                        const allFiles = document.querySelectorAll(`#group_${groupIdx} .dup-file`);
                        allFiles.forEach(el => {
                            const pathEl = el.querySelector('.path');
                            if (pathEl && pathEl.textContent === path) {
                                el.style.opacity = '0.4';
                                const statusEl = el.querySelector('.status');
                                if (statusEl) statusEl.textContent = t('deleted');
                                const btn = el.querySelector('.delete-btn');
                                if (btn) btn.outerHTML = `<span class="deleted-label">${t('deleted_label')}</span>`;
                            }
                        });
                    }
                } catch (e) {
                    console.error('Delete failed:', path, e);
                }
            }
            
            if (groupBtn) {
                groupBtn.textContent = t('deleted_n_files', successCount, files.length);
            }
        }
        
        async function deleteAllBackedUpFiles() {
            // 收集所有已备份文件的路径
            const backedUpFiles = allDuplicates
                .filter(item => item.type === 'backed_up')
                .map(item => item.files[0].path);
            
            if (backedUpFiles.length === 0) {
                alert(t('no_backed_files'));
                return;
            }
            
            if (!confirm(t('confirm_delete_all_backed', backedUpFiles.length))) {
                return;
            }
            
            const btn = document.getElementById('deleteAllBackedUp');
            if (btn) {
                btn.disabled = true;
                btn.textContent = t('deleting_progress', 0, backedUpFiles.length);
            }
            
            let successCount = 0;
            let failCount = 0;
            
            for (let i = 0; i < backedUpFiles.length; i++) {
                const path = backedUpFiles[i];
                
                try {
                    const resp = await fetch('/delete-file', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({path: path})
                    });
                    const result = await resp.json();
                    
                    if (result.success) {
                        successCount++;
                        
                        // 更新对应的UI元素
                        const allFileEls = document.querySelectorAll('.dup-file');
                        allFileEls.forEach(el => {
                            const pathEl = el.querySelector('.path');
                            if (pathEl && pathEl.textContent === path) {
                                el.style.opacity = '0.4';
                                const statusEl = el.querySelector('.status');
                                if (statusEl) statusEl.textContent = '🗑️ 已删除';
                                const delBtn = el.querySelector('.delete-btn');
                                if (delBtn) delBtn.outerHTML = `<span class="deleted-label">${t('deleted_label')}</span>`;
                            }
                        });
                    } else {
                        failCount++;
                    }
                } catch (e) {
                    failCount++;
                    console.error('Delete failed:', path, e);
                }
                
                // 更新进度
                if (btn && (i + 1) % 5 === 0) {
                    btn.textContent = t('deleting_progress', i + 1, backedUpFiles.length);
                }
            }
            
            if (btn) {
                if (failCount === 0) {
                    btn.textContent = t('deleted_all', successCount);
                    btn.style.background = 'rgba(81,207,102,0.3)';
                } else {
                    btn.textContent = t('deleted_with_fail', successCount, failCount);
                    btn.disabled = false;
                }
            }
        }
        
        function exportReport() {
            fetch('/status')
                .then(r => r.json())
                .then(data => {
                    let report = '重复文件扫描报告\\n';
                    report += '生成时间: ' + new Date().toLocaleString() + '\\n';
                    report += '='.repeat(60) + '\\n\\n';
                    
                    if (data.stats) {
                        report += `发现 ${data.stats.groups} 组重复\\n`;
                        report += `共 ${data.stats.files} 个文件\\n`;
                        report += `可释放空间: ${data.stats.wasted}\\n\\n`;
                    }
                    
                    report += data.log.join('\\n') + '\\n\\n';
                    
                    if (data.duplicates) {
                        data.duplicates.forEach((group, i) => {
                            report += `【第 ${i + 1} 组】 ${group.files.length} 个文件，大小: ${group.size}\\n`;
                            group.files.forEach(f => {
                                const status = f.keep ? '保留' : '删除';
                                report += `  [${status}] ${f.path}\\n`;
                            });
                            report += '\\n';
                        });
                    }
                    
                    const blob = new Blob([report], {type: 'text/plain'});
                    const a = document.createElement('a');
                    a.href = URL.createObjectURL(blob);
                    a.download = 'duplicate_report.txt';
                    a.click();
                });
        }
    </script>
</body>
</html>
'''


class RequestHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass
    
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        
        if path == '/':
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.end_headers()
            self.wfile.write(get_html_page().encode('utf-8'))
        
        elif path == '/status':
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(scan_state, ensure_ascii=False).encode('utf-8'))
        
        elif path == '/thumb':
            # 生成缩略图
            params = parse_qs(parsed.query)
            filepath = params.get('path', [''])[0]
            
            if filepath and os.path.exists(filepath):
                thumb_data, mime_type = generate_thumbnail(filepath)
                if thumb_data:
                    self.send_response(200)
                    self.send_header('Content-Type', mime_type)
                    self.send_header('Cache-Control', 'max-age=86400')
                    self.end_headers()
                    self.wfile.write(thumb_data)
                    return
            self.send_error(404)
        
        elif path == '/file':
            # 获取原始文件（用于预览大图）
            params = parse_qs(parsed.query)
            filepath = params.get('path', [''])[0]
            
            if filepath and os.path.exists(filepath):
                try:
                    mime_type = get_mime_type(filepath)
                    with open(filepath, 'rb') as f:
                        data = f.read()
                    
                    self.send_response(200)
                    self.send_header('Content-Type', mime_type)
                    self.send_header('Cache-Control', 'max-age=3600')
                    self.end_headers()
                    self.wfile.write(data)
                except Exception as e:
                    self.send_error(500, str(e))
            else:
                self.send_error(404)
        
        else:
            self.send_error(404)
    
    def do_POST(self):
        if self.path == '/pick-dir':
            path = pick_directory()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({"path": path}).encode('utf-8'))
        
        elif self.path == '/open-in-finder':
            content_length = int(self.headers['Content-Length'])
            body = self.rfile.read(content_length)
            params = json.loads(body)
            filepath = params.get('path', '')
            
            if filepath:
                open_in_finder(filepath)
            
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"status": "ok"}')
        
        elif self.path == '/delete-file':
            content_length = int(self.headers['Content-Length'])
            body = self.rfile.read(content_length)
            params = json.loads(body)
            filepath = params.get('path', '')
            
            result = {"success": False}
            
            if filepath and os.path.exists(filepath):
                try:
                    # 移到废纸篓
                    ret = os.system(f'osascript -e \'tell application "Finder" to delete POSIX file "{filepath}"\'')
                    if ret == 0:
                        result = {"success": True}
                    else:
                        result = {"success": False, "error": "Finder 命令失败"}
                except Exception as e:
                    result = {"success": False, "error": str(e)}
            else:
                result = {"success": False, "error": "文件不存在"}
            
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(result).encode('utf-8'))
        
        elif self.path == '/start':
            content_length = int(self.headers['Content-Length'])
            body = self.rfile.read(content_length)
            params = json.loads(body)
            
            extensions = set(params.get('extensions', []))
            custom = params.get('customExt', '')
            if custom:
                for ext in custom.split(','):
                    ext = ext.strip().lower()
                    if ext and not ext.startswith('.'):
                        ext = '.' + ext
                    if ext:
                        extensions.add(ext)
            
            scan_mode = params.get('scanMode', 'duplicate')
            
            if scan_mode == 'duplicate':
                thread = threading.Thread(
                    target=run_scan,
                    args=(
                        params.get('scanDirs', []),
                        extensions,
                        params.get('strategy', 'oldest'),
                        params.get('priorityDir', ''),
                        params.get('mode', 'dryrun'),
                        params.get('excludeDirs', [])
                    )
                )
            else:
                thread = threading.Thread(
                    target=run_backup_verify,
                    args=(
                        params.get('sourceDir', ''),
                        params.get('backupDirs', []),
                        extensions,
                        params.get('mode', 'dryrun')
                    )
                )
            
            thread.daemon = True
            thread.start()
            
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"status": "started"}')
        
        elif self.path == '/stop':
            scan_state["running"] = False
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"status": "stopped"}')
        
        else:
            self.send_error(404)


def find_free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('', 0))
        return s.getsockname()[1]


def main():
    port = find_free_port()
    server = HTTPServer(('127.0.0.1', port), RequestHandler)
    
    url = f'http://127.0.0.1:{port}'
    print(f"\n🚀 File Organizer started!")
    print(f"📍 URL: {url}")
    print(f"\nOpening browser...")
    print(f"(If browser doesn't open automatically, please visit the URL above)")
    print(f"\nPress Ctrl+C to exit\n")
    
    webbrowser.open(url)
    
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n👋 Goodbye!")
        server.shutdown()


if __name__ == "__main__":
    main()
