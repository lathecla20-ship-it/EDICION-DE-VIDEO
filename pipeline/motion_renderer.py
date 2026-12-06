#!/usr/bin/env python3
"""HTML/CSS/SVG -> PNG/WebM motion graphic overlay renderer using Playwright."""
import asyncio
import json
import subprocess
import sys
from pathlib import Path
from playwright.async_api import async_playwright


BASE_CSS = """
@font-face {
  font-family: 'InterLocal';
  src: url('file:///home/antigravity/.local/share/fonts/Inter.ttf') format('truetype');
  font-weight: 100 900;
}
@font-face {
  font-family: 'JakartaLocal';
  src: url('file:///home/antigravity/.local/share/fonts/PlusJakartaSans.ttf') format('truetype');
  font-weight: 200 800;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  width: 1920px; height: 1080px; overflow: hidden;
  font-family: 'InterLocal', 'JakartaLocal', sans-serif;
  background: transparent; color: #F8FAFC;
}
"""


async def render_html_to_png(html: str, out_png: str, width: int = 1920, height: int = 1080, transparent: bool = True):
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page(viewport={"width": width, "height": height})
        await page.set_content(html, wait_until="load")
        await page.screenshot(path=out_png, omit_background=transparent)
        await browser.close()
    return out_png


def render_sync(html: str, out_png: str, width: int = 1920, height: int = 1080, transparent: bool = True):
    return asyncio.run(render_html_to_png(html, out_png, width, height, transparent))


if __name__ == "__main__":
    print("motion_renderer ready (Playwright Chromium + Inter/PlusJakartaSans)")
