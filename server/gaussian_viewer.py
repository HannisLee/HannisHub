"""高斯泼溅（3DGS）PLY 查看器：托管 GaussianViewer 子仓库中的 SuperSplat 前端。

子仓库位于 vendor/gaussian-viewer（MIT，上游 reagan99/GaussianViewer，即 VS Code 插件
GaussianViewer.gaussian-viewer 的源码仓库）。插件本体运行在 VS Code webview 中，这里用
自写的宿主页面 gaussian_viewer_host.html 模拟 acquireVsCodeApi，原样加载插件的
optimized-vscode-supersplat.js 与 SuperSplat 编辑器，保证显示与交互和插件一致。
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

ROOT_DIR = Path(__file__).resolve().parent.parent
VENDOR_DIR = ROOT_DIR / "vendor" / "gaussian-viewer"
MEDIA_DIR = VENDOR_DIR / "media"
HOST_PAGE = Path(__file__).resolve().parent / "gaussian_viewer_host.html"

# 宿主页面路径与插件静态资源挂载点，前端 iframe 指向 VIEWER_PATH。
VIEWER_PATH = "/gaussian-viewer/"
MEDIA_MOUNT = "/gaussian-viewer/media"

router = APIRouter()


def is_available() -> bool:
    """子仓库已检出且包含插件前端入口。"""
    return (MEDIA_DIR / "optimized-vscode-supersplat.js").is_file() and (MEDIA_DIR / "supersplat" / "index.js").is_file()


@router.get(VIEWER_PATH, response_class=HTMLResponse)
async def gaussian_viewer_page() -> HTMLResponse:
    """返回查看器宿主页面；待加载文件由查询参数 src / name 指定，在浏览器端校验。"""
    if not is_available():
        raise HTTPException(status_code=503, detail="GaussianViewer 子仓库未检出，请执行 git submodule update --init vendor/gaussian-viewer")
    return HTMLResponse(HOST_PAGE.read_text(encoding="utf-8"), headers={
        "Cache-Control": "no-store",
        "X-Frame-Options": "SAMEORIGIN",
    })


def media_app() -> StaticFiles:
    """插件静态资源（SuperSplat 构建产物等），StaticFiles 自带 ETag / 304。"""
    return StaticFiles(directory=MEDIA_DIR, check_dir=False)
