#!/usr/bin/env python3
"""
智能重复文件查找工具 - 网页版 v3
Duplicate File Finder - Web UI

零依赖！运行后自动打开浏览器。
支持原生目录选择对话框。

用法: python3 find_duplicates_web.py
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

# ============ 文件类型定义 ============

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

# ============ 全局状态 ============

scan_state = {
    "running": False,
    "progress": "",
    "progress_percent": 0,
    "log": [],
    "duplicates": [],
    "stats": {}
}


def pick_directory():
    """使用 macOS 原生对话框选择目录"""
    script = '''
    tell application "System Events"
        activate
    end tell
    set chosenFolder to choose folder with prompt "选择目录"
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
        print(f"缩略图生成失败: {e}")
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
        add_log(f"🔍 开始扫描...")
        add_log(f"📂 目录: {', '.join(dirs)}")
        if exclude_dirs:
            add_log(f"🚫 排除: {', '.join(exclude_dirs)}")
        add_log(f"📄 扩展名: {', '.join(sorted(extensions))}")
        
        all_files = []
        total_size = 0
        
        for scan_dir in dirs:
            if not scan_state["running"]:
                break
            
            root = Path(scan_dir).expanduser().resolve()
            if not root.exists():
                add_log(f"⚠️ 目录不存在: {root}")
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
                                    scan_state["progress"] = f"已发现 {len(all_files)} 个文件..."
                        except:
                            pass
        
        if not scan_state["running"]:
            add_log("⏹️ 扫描已停止")
            scan_state["running"] = False
            return
        
        add_log(f"✅ 发现 {len(all_files)} 个文件，总大小 {format_size(total_size)}")
        
        scan_state["progress"] = "计算哈希值..."
        size_groups = defaultdict(list)
        for f in all_files:
            try:
                size_groups[f.stat().st_size].append(f)
            except:
                pass
        
        potential = {s: fs for s, fs in size_groups.items() if len(fs) > 1}
        files_to_hash = sum(len(fs) for fs in potential.values())
        add_log(f"🔐 {files_to_hash} 个文件需要计算哈希")
        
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
                    scan_state["progress"] = f"哈希: {processed}/{files_to_hash}"
                    scan_state["progress_percent"] = percent
        
        if not scan_state["running"]:
            add_log("⏹️ 扫描已停止")
            scan_state["running"] = False
            return
        
        duplicates = {h: fs for h, fs in hash_groups.items() if len(fs) > 1}
        
        if not duplicates:
            add_log("🎉 没有找到重复文件！")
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
        
        add_log(f"📊 发现 {total_groups} 组重复，可释放 {format_size(total_wasted)}")
        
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
                        add_log(f"⚠️ 删除失败: {filepath} - {e}")
            
            result_groups.append(group_info)
        
        scan_state["duplicates"] = result_groups
        
        if mode == "dryrun":
            add_log("✅ 扫描完成（Dry Run 模式，未删除文件）")
        else:
            add_log(f"✅ 完成！删除 {deleted_count} 个文件，释放 {format_size(deleted_size)}")
        
    except Exception as e:
        add_log(f"❌ 错误: {e}")
    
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

HTML_PAGE = '''<!DOCTYPE html>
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
    </style>
</head>
<body>
    <div class="container">
        <h1>🔍 重复文件查找工具</h1>
        
        <!-- 文件类型 -->
        <div class="card">
            <h2>📁 文件类型</h2>
            <div id="fileTypes"></div>
            <input type="text" id="customExt" placeholder="自定义扩展名（逗号分隔，如: .psd, .ai, .ts）">
        </div>
        
        <!-- 扫描目录 -->
        <div class="card">
            <h2>📂 扫描目录</h2>
            <div class="dir-picker">
                <div class="dir-list" id="scanDirList">
                    <div class="empty-hint">点击下方按钮添加要扫描的目录</div>
                </div>
                <button class="add-dir-btn" onclick="addScanDir()">+ 添加目录</button>
            </div>
        </div>
        
        <!-- 排除目录 -->
        <div class="card">
            <h2>🚫 排除目录（可选）</h2>
            <p style="color:#888; font-size:0.9em; margin-bottom:10px;">这些目录及其子目录会被跳过，不参与扫描</p>
            <div class="dir-picker">
                <div class="dir-list exclude-list" id="excludeDirList">
                    <div class="empty-hint">无排除目录</div>
                </div>
                <button class="add-dir-btn" onclick="addExcludeDir()">+ 添加排除目录</button>
            </div>
        </div>
        
        <!-- 保留策略 -->
        <div class="card">
            <h2>🎯 保留策略</h2>
            <div class="radio-group">
                <div class="radio-item">
                    <input type="radio" name="strategy" id="oldest" value="oldest" checked>
                    <label for="oldest">保留最早的</label>
                </div>
                <div class="radio-item">
                    <input type="radio" name="strategy" id="newest" value="newest">
                    <label for="newest">保留最新的</label>
                </div>
                <div class="radio-item">
                    <input type="radio" name="strategy" id="shortest" value="shortest_path">
                    <label for="shortest">保留路径最短的</label>
                </div>
                <div class="radio-item">
                    <input type="radio" name="strategy" id="longest" value="longest_path">
                    <label for="longest">保留路径最长的</label>
                </div>
            </div>
            
            <div style="margin-top: 15px;">
                <label style="color: #888; font-size: 0.9em;">优先保留此目录下的文件（可选）：</label>
                <div class="priority-dir-display">
                    <div class="path empty" id="priorityDirPath">未设置</div>
                    <div class="priority-dir-btns">
                        <button class="select-btn" onclick="selectPriorityDir()">选择</button>
                        <button class="clear-btn" onclick="clearPriorityDir()">清除</button>
                    </div>
                </div>
            </div>
        </div>
        
        <!-- 操作模式 -->
        <div class="card">
            <h2>⚙️ 操作模式</h2>
            <div class="radio-group">
                <div class="radio-item">
                    <input type="radio" name="mode" id="dryrun" value="dryrun" checked>
                    <label for="dryrun" class="mode-safe">🔍 仅生成报告（Dry Run）</label>
                </div>
                <div class="radio-item">
                    <input type="radio" name="mode" id="trash" value="trash">
                    <label for="trash">🗑️ 移到废纸篓</label>
                </div>
                <div class="radio-item">
                    <input type="radio" name="mode" id="delete" value="delete">
                    <label for="delete" class="mode-warning">⚠️ 永久删除</label>
                </div>
            </div>
        </div>
        
        <!-- 控制按钮 -->
        <div class="card">
            <div class="btn-group">
                <button class="btn-primary" id="startBtn" onclick="startScan()">🚀 开始扫描</button>
                <button class="btn-secondary" id="stopBtn" onclick="stopScan()" disabled>⏹️ 停止</button>
                <button class="btn-secondary" id="exportBtn" onclick="exportReport()" disabled>💾 导出报告</button>
            </div>
            <div id="progress"></div>
            <div id="progressBar" style="display:none; margin-top:15px;">
                <div class="progress-text" id="progressText">准备中...</div>
                <div class="progress-bar-container">
                    <div class="progress-bar" id="progressBarInner"></div>
                </div>
            </div>
        </div>
        
        <!-- 日志 -->
        <div class="card">
            <h2>📋 扫描日志</h2>
            <div id="log">准备就绪，点击「开始扫描」</div>
        </div>
        
        <!-- 结果 -->
        <div id="results"></div>
    </div>
    
    <!-- 加载遮罩 -->
    <div class="loading-overlay hidden" id="loadingOverlay">
        <div class="loading-text">📂 请在弹出的对话框中选择目录...</div>
    </div>
    
    <!-- 图片预览弹窗 -->
    <div class="preview-modal hidden" id="previewModal" onclick="closePreview()">
        <span class="close-hint">点击任意处关闭</span>
        <img id="previewImage" src="" alt="预览">
    </div>

    <script>
        const fileCategories = ''' + json.dumps(FILE_CATEGORIES, ensure_ascii=False) + ''';
        const defaultCheckedCategories = ['照片', '视频'];
        
        let scanDirs = [];
        let priorityDir = '';
        let excludeDirs = [];
        
        // 构建文件类型UI
        const fileTypesDiv = document.getElementById('fileTypes');
        
        for (const [category, extensions] of Object.entries(fileCategories)) {
            const section = document.createElement('div');
            section.className = 'category-section';
            const isDefaultChecked = defaultCheckedCategories.includes(category);
            
            section.innerHTML = `
                <div class="category-header">
                    <input type="checkbox" id="cat_${category}" 
                           onchange="toggleCategory('${category}')"
                           ${isDefaultChecked ? 'checked' : ''}>
                    <label for="cat_${category}">${category}</label>
                    <small>${extensions.length} 种格式</small>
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
        
        function renderScanDirs() {
            const listEl = document.getElementById('scanDirList');
            if (scanDirs.length === 0) {
                listEl.innerHTML = '<div class="empty-hint">点击下方按钮添加要扫描的目录</div>';
            } else {
                listEl.innerHTML = scanDirs.map((dir, i) => `
                    <div class="dir-item">
                        <span class="path">${dir}</span>
                        <button class="remove-btn" onclick="removeScanDir(${i})">移除</button>
                    </div>
                `).join('');
            }
        }
        
        async function addScanDir() {
            document.getElementById('loadingOverlay').classList.remove('hidden');
            try {
                const resp = await fetch('/pick-dir', { method: 'POST' });
                const data = await resp.json();
                if (data.path && !scanDirs.includes(data.path)) {
                    scanDirs.push(data.path);
                    renderScanDirs();
                }
            } catch (e) {
                console.error('选择目录失败:', e);
            }
            document.getElementById('loadingOverlay').classList.add('hidden');
        }
        
        function removeScanDir(index) {
            scanDirs.splice(index, 1);
            renderScanDirs();
        }
        
        // 排除目录相关函数
        function renderExcludeDirs() {
            const listEl = document.getElementById('excludeDirList');
            if (excludeDirs.length === 0) {
                listEl.innerHTML = '<div class="empty-hint">无排除目录</div>';
            } else {
                listEl.innerHTML = excludeDirs.map((dir, i) => `
                    <div class="dir-item">
                        <span class="path">${dir}</span>
                        <button class="remove-btn" onclick="removeExcludeDir(${i})">移除</button>
                    </div>
                `).join('');
            }
        }
        
        async function addExcludeDir() {
            document.getElementById('loadingOverlay').classList.remove('hidden');
            try {
                const resp = await fetch('/pick-dir', { method: 'POST' });
                const data = await resp.json();
                if (data.path && !excludeDirs.includes(data.path)) {
                    excludeDirs.push(data.path);
                    renderExcludeDirs();
                }
            } catch (e) {
                console.error('选择目录失败:', e);
            }
            document.getElementById('loadingOverlay').classList.add('hidden');
        }
        
        function removeExcludeDir(index) {
            excludeDirs.splice(index, 1);
            renderExcludeDirs();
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
                console.error('选择目录失败:', e);
            }
            document.getElementById('loadingOverlay').classList.add('hidden');
        }
        
        function clearPriorityDir() {
            priorityDir = '';
            const pathEl = document.getElementById('priorityDirPath');
            pathEl.textContent = '未设置';
            pathEl.classList.add('empty');
        }
        
        let pollInterval = null;
        
        async function startScan() {
            const selectedExtensions = [];
            document.querySelectorAll('.ext-grid input:checked').forEach(cb => {
                selectedExtensions.push(cb.value);
            });
            
            const customExt = document.getElementById('customExt').value;
            const strategy = document.querySelector('input[name="strategy"]:checked').value;
            const mode = document.querySelector('input[name="mode"]:checked').value;
            
            if (selectedExtensions.length === 0 && !customExt) {
                alert('请至少选择一种文件类型！');
                return;
            }
            
            if (scanDirs.length === 0) {
                alert('请至少添加一个扫描目录！');
                return;
            }
            
            if (mode === 'delete') {
                if (!confirm('⚠️ 警告！\\n\\n你选择了「永久删除」模式！\\n删除的文件将无法恢复！\\n\\n确定要继续吗？')) {
                    return;
                }
            } else if (mode === 'trash') {
                if (!confirm('你选择了「移到废纸篓」模式。\\n\\n确定要继续吗？')) {
                    return;
                }
            }
            
            document.getElementById('startBtn').disabled = true;
            document.getElementById('stopBtn').disabled = false;
            document.getElementById('exportBtn').disabled = true;
            document.getElementById('progress').style.display = 'block';
            document.getElementById('progress').textContent = '正在启动...';
            document.getElementById('log').textContent = '';
            document.getElementById('results').innerHTML = '';
            
            try {
                await fetch('/start', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({
                        extensions: selectedExtensions,
                        customExt,
                        scanDirs,
                        excludeDirs,
                        strategy,
                        priorityDir,
                        mode
                    })
                });
                
                pollInterval = setInterval(pollStatus, 500);
            } catch (e) {
                alert('启动失败: ' + e);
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
                if (data.progress && data.progress.includes('哈希')) {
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
        
        function showResults(data) {
            allDuplicates = data.duplicates;
            currentPage = 1;
            renderResults(data.stats);
        }
        
        function renderResults(stats) {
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
            
            let html = `
                <div class="card">
                    <h2>📊 扫描结果</h2>
                    <div class="stats">
                        <div class="stat-item">
                            <div class="stat-value">${stats.groups}</div>
                            <div class="stat-label">组重复</div>
                        </div>
                        <div class="stat-item">
                            <div class="stat-value">${stats.files}</div>
                            <div class="stat-label">个文件</div>
                        </div>
                        <div class="stat-item">
                            <div class="stat-value">${stats.wasted}</div>
                            <div class="stat-label">可释放</div>
                        </div>
                    </div>
                    
                    <div class="pagination">
                        <button class="btn-secondary" onclick="prevPage()" ${currentPage === 1 ? 'disabled' : ''}>⬅ 上一页</button>
                        <span class="page-info">第 ${currentPage} / ${totalPages} 页（共 ${allDuplicates.length} 组）</span>
                        <button class="btn-secondary" onclick="nextPage()" ${currentPage === totalPages ? 'disabled' : ''}>下一页 ➡</button>
                    </div>
            `;
            
            pageItems.forEach((group, i) => {
                const globalIdx = startIdx + i;
                const groupId = `group_${globalIdx}`;
                html += `
                    <div class="dup-group" id="${groupId}">
                        <div class="dup-header">
                            <span>第 ${globalIdx + 1} 组 · ${group.files.length} 个文件</span>
                            <span>大小: ${group.size}</span>
                        </div>
                `;
                group.files.forEach((file, fileIdx) => {
                    const cls = file.keep ? 'keep' : 'delete';
                    const status = file.keep ? '✅ 保留' : '❌ 删除';
                    const escapedPath = file.path.replace(/'/g, "\\\\'").replace(/"/g, '\\\\"');
                    const fileId = `file_${globalIdx}_${fileIdx}`;
                    
                    let thumbHtml = '';
                    if (isImage(file.path)) {
                        thumbHtml = `<img class="thumbnail" src="/thumb?path=${encodeURIComponent(file.path)}" 
                                         onclick="showPreview('${escapedPath}')" 
                                         onerror="this.outerHTML='<div class=\\'no-thumb\\'>🖼</div>'"
                                         loading="lazy"
                                         title="点击预览大图">`;
                    } else {
                        thumbHtml = `<div class="no-thumb">${getFileIcon(file.path)}</div>`;
                    }
                    
                    // 删除按钮（保留的文件不显示删除按钮）
                    let actionHtml = '';
                    if (!file.keep) {
                        actionHtml = `<button class="delete-btn" id="btn_${fileId}" onclick="deleteFile('${escapedPath}', '${fileId}')">🗑️ 删除</button>`;
                    }
                    
                    html += `
                        <div class="dup-file ${cls}" id="${fileId}">
                            ${thumbHtml}
                            <span class="status" id="status_${fileId}">${status}</span>
                            <span class="path" onclick="openInFinder('${escapedPath}')" title="点击在 Finder 中显示">${file.path}</span>
                            <span class="mtime">${file.mtime}</span>
                            ${actionHtml}
                        </div>
                    `;
                });
                
                // 组操作按钮
                const deleteFiles = group.files.filter(f => !f.keep);
                if (deleteFiles.length > 0) {
                    const filesJson = JSON.stringify(deleteFiles.map(f => f.path)).replace(/'/g, "\\\\'").replace(/"/g, '&quot;');
                    html += `
                        <div class="group-actions">
                            <button class="group-delete-btn" id="groupbtn_${globalIdx}" onclick="deleteGroup(${globalIdx}, '${filesJson}')">
                                🗑️ 删除本组 ${deleteFiles.length} 个标记文件
                            </button>
                            <span style="color:#888; font-size:0.85em; line-height:2;">释放 ${group.size}</span>
                        </div>
                    `;
                }
                
                html += '</div>';
            });
            
            if (totalPages > 1) {
                html += `
                    <div class="pagination">
                        <button class="btn-secondary" onclick="prevPage()" ${currentPage === 1 ? 'disabled' : ''}>⬅ 上一页</button>
                        <span class="page-info">第 ${currentPage} / ${totalPages} 页</span>
                        <button class="btn-secondary" onclick="nextPage()" ${currentPage === totalPages ? 'disabled' : ''}>下一页 ➡</button>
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
                renderResults(lastStats);
            }
        }
        
        function nextPage() {
            const totalPages = Math.ceil(allDuplicates.length / itemsPerPage);
            if (currentPage < totalPages) {
                currentPage++;
                renderResults(lastStats);
            }
        }
        
        let lastStats = {};
        
        // 修改 pollStatus 保存 stats
        const originalShowResults = showResults;
        showResults = function(data) {
            lastStats = data.stats;
            originalShowResults(data);
        };
        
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
            if (!silent && !confirm('确定要将此文件移到废纸篓吗？\\n\\n' + path)) {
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
                        if (statusEl) statusEl.textContent = '🗑️ 已删除';
                        if (btn) btn.outerHTML = '<span class="deleted-label">已删除</span>';
                    }
                    return true;
                } else {
                    alert('删除失败: ' + (result.error || '未知错误'));
                    if (btn) btn.disabled = false;
                    return false;
                }
            } catch (e) {
                alert('删除失败: ' + e);
                if (btn) btn.disabled = false;
                return false;
            }
        }
        
        async function deleteGroup(groupIdx, filesJson) {
            const files = JSON.parse(filesJson.replace(/&quot;/g, '"'));
            
            if (!confirm(`确定要将本组 ${files.length} 个文件移到废纸篓吗？`)) {
                return;
            }
            
            const groupBtn = document.getElementById('groupbtn_' + groupIdx);
            if (groupBtn) {
                groupBtn.disabled = true;
                groupBtn.textContent = '⏳ 删除中...';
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
                                if (statusEl) statusEl.textContent = '🗑️ 已删除';
                                const btn = el.querySelector('.delete-btn');
                                if (btn) btn.outerHTML = '<span class="deleted-label">已删除</span>';
                            }
                        });
                    }
                } catch (e) {
                    console.error('删除失败:', path, e);
                }
            }
            
            if (groupBtn) {
                groupBtn.textContent = `✅ 已删除 ${successCount}/${files.length} 个文件`;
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
            self.wfile.write(HTML_PAGE.encode('utf-8'))
        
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
    print(f"\n🚀 重复文件查找工具已启动！")
    print(f"📍 地址: {url}")
    print(f"\n正在打开浏览器...")
    print(f"（如果浏览器没有自动打开，请手动访问上面的地址）")
    print(f"\n按 Ctrl+C 退出\n")
    
    webbrowser.open(url)
    
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n👋 再见！")
        server.shutdown()


if __name__ == "__main__":
    main()
