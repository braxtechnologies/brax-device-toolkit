import re
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / 'brax_snwriter' / 'app' / 'web'
IMPORT_RE = re.compile(r"""(?:\b(?:import|export)\b[^'"]*?\bfrom\s*|\bimport\s*\(?\s*)['"]([^'"]+)['"]""")
PAGE_ASSET_RE = re.compile(r"""<(?:script[^>]*\bsrc|link[^>]*\bhref)=['"]([^'"]+)['"]""")
TEXT_SUFFIXES = {'.html', '.js', '.mjs', '.css', '.json', '.txt', '.md'}
# XML namespace identifiers Preact needs to create SVG/MathML elements; nothing is fetched from them.
NAMESPACE_URIS = (
    'http://www.w3.org/2000/svg',
    'http://www.w3.org/1998/Math/MathML',
    'http://www.w3.org/1999/xhtml',
)
ROUTE_MODULE_RE = re.compile(r"""module:\s*'([^']+)'""")


def is_licence(path):
    name = path.name.lower()
    return 'licen' in name or name.startswith('ofl')


class WebAssetsTests(unittest.TestCase):
    def test_every_import_resolves(self):
        sources = sorted(WEB.glob('js/**/*.js')) + sorted(WEB.glob('vendor/*.mjs'))
        self.assertTrue(sources, 'no JS sources found')
        checked = 0
        for source in sources:
            for spec in IMPORT_RE.findall(source.read_text(encoding='utf-8')):
                self.assertRegex(spec, r'^\.{1,2}/', f'{source.relative_to(WEB)} has a bare import {spec}')
                target = (source.parent / spec).resolve()
                self.assertTrue(target.is_file(), f'{source.relative_to(WEB)} imports missing {spec}')
                checked += 1
        index = WEB / 'index.html'
        for spec in PAGE_ASSET_RE.findall(index.read_text(encoding='utf-8')):
            self.assertTrue((WEB / spec).resolve().is_file(), f'index.html loads missing {spec}')
            checked += 1
        self.assertGreater(checked, 0)

    def test_no_remote_urls(self):
        for path in sorted(WEB.rglob('*')):
            if not path.is_file() or path.suffix not in TEXT_SUFFIXES or is_licence(path):
                continue
            text = path.read_text(encoding='utf-8')
            for uri in NAMESPACE_URIS:
                text = text.replace(uri, '')
            match = re.search(r'https?://\S{0,60}', text)
            self.assertIsNone(match, f'remote URL in {path.relative_to(WEB)}: {match and match.group()}')

    def test_every_route_has_a_screen(self):
        modules = ROUTE_MODULE_RE.findall((WEB / 'js' / 'routes.js').read_text(encoding='utf-8'))
        self.assertEqual(len(modules), 9)
        for module in modules:
            self.assertTrue((WEB / 'js' / 'screens' / module).is_file(), module)

    def test_all_routes_have_screens(self):
        # Every SideNav route (and the recovery route) renders a real screen that app.js imports,
        # and the device state screens app.js shows before a device task exist.
        app = (WEB / 'js' / 'app.js').read_text(encoding='utf-8')
        modules = ROUTE_MODULE_RE.findall((WEB / 'js' / 'routes.js').read_text(encoding='utf-8'))
        self.assertIn('states/Recovery.js', modules)
        for module in modules:
            self.assertNotEqual(module, 'Placeholder.js')
            self.assertTrue((WEB / 'js' / 'screens' / module).is_file(), module)
            self.assertIn(f"'./screens/{module}'", app, module)
        for name in ('FirstRun', 'Home', 'Logs', 'Settings'):
            self.assertTrue((WEB / 'js' / 'screens' / f'{name}.js').is_file(), name)
        for name in ('NoDevice', 'ChipOnly', 'WrongMode', 'Unsupported', 'Recovery'):
            self.assertTrue((WEB / 'js' / 'screens' / 'states' / f'{name}.js').is_file(), name)
            self.assertIn(f"'./screens/states/{name}.js'", app, name)

    def test_fonts_are_open(self):
        css = (WEB / 'styles' / 'toolkit.css').read_text(encoding='utf-8')
        self.assertNotIn('Kinetika', css)
        self.assertNotIn('Etica', css)
        for font in ('InterTight-SemiBold.woff2', 'JetBrainsMono-Regular.woff2'):
            self.assertTrue((WEB / 'styles' / 'fonts' / font).is_file(), font)


if __name__ == '__main__':
    unittest.main()
