"""Static acceptance check for any static web app task (runs inside the factory sandbox, Python stdlib only).

The browser behaviour is tested later, on staging (ops/apps/ship.py); this checks what the hosting requires:
index.html at the top, scripts in files (the content policy blocks inline code), nothing loaded from elsewhere,
and only file types the host serves.
"""
import re
import unittest
from pathlib import Path

ROOT = Path('.')
ALLOWED = {'.html', '.css', '.js', '.mjs', '.json', '.svg', '.png', '.jpg', '.jpeg', '.gif', '.webp', '.ico', '.txt',
           '.woff2', '.webmanifest', '.mp3', '.ogg', '.md'}
EXTERNAL = re.compile(r'(src|<link[^>]*href)\s*=\s*["\']?(https?:)?//|\bimport\(\s*["\']https?:|new\s+WebSocket\b|\beval\s*\(|javascript:|url\(\s*["\']?(https?:)?//|import\s[^;]*["\']https?://|'
                      r'fetch\(\s*["\']https?://')


def files():
    return [p for p in ROOT.rglob('*') if p.is_file() and not any(part.startswith('.') for part in p.parts)]


class StaticApp(unittest.TestCase):
    def test_index_html_at_the_top(self):
        self.assertTrue((ROOT / 'index.html').is_file(), 'index.html must be at the top of the app')

    def test_scripts_are_files_not_inline(self):
        for page in ROOT.rglob('*.html'):
            html = page.read_text(errors='replace')
            for body in re.findall(r'<script\b[^>]*>(.*?)</script>', html, re.S | re.I):
                self.assertEqual(body.strip(), '', f'{page}: inline script code is blocked by the content policy; use a .js file')
            self.assertNotRegex(html, r'\son[a-z]+\s*=', f'{page}: inline event handlers are blocked by the content policy')

    def test_nothing_external_and_only_static_files(self):
        for path in files():
            self.assertIn(path.suffix.lower(), ALLOWED, f'{path}: not a static file type the host serves')
            if path.suffix.lower() in ('.html', '.css', '.js', '.mjs'):
                self.assertNotRegex(path.read_text(errors='replace'), EXTERNAL,
                                    f'{path}: external resources are blocked by the content policy; keep everything local')


if __name__ == '__main__':
    unittest.main()
