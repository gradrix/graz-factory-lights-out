import unittest

from ops.zones import webtool


class TextTests(unittest.TestCase):
    def test_html_becomes_readable_text_without_scripts_or_styles(self):
        title, text = webtool.html_text(
            '<html><head><title> Docs  page </title><style>p{color:red}</style><script>alert(1)</script></head>'
            '<body><h1>Install</h1><p>Run   <code>pip install x</code>.</p><noscript>enable js</noscript>'
            '<ul><li>one</li><li>two</li></ul></body></html>')
        self.assertEqual(title, 'Docs page')
        self.assertNotIn('alert', text)
        self.assertNotIn('color', text)
        self.assertNotIn('enable js', text)
        self.assertEqual(text.splitlines(), ['Install', 'Run pip install x.', 'one', 'two'])

    def test_pages_are_cut_to_the_limit_and_say_so(self):
        page = webtool.render_page('https://e.org/', 'text/html; charset=utf-8', b'<p>' + b'word ' * 1000 + b'</p>', limit=100)
        self.assertTrue(page.startswith('URL: https://e.org/\n'))
        self.assertIn('[cut at 100 characters of 4999]', page)
        self.assertLess(len(page), 300)

    def test_plain_text_and_json_pass_through_other_types_are_refused(self):
        self.assertIn('{"a": 1}', webtool.render_page('https://e.org/a.json', 'application/json', b'{"a": 1}', limit=50))
        self.assertIn('hello', webtool.render_page('https://e.org/a.txt', 'text/plain', b'hello', limit=50))
        self.assertIn('not text', webtool.render_page('https://e.org/a.png', 'image/png', b'\x89PNG', limit=50))

    def test_an_unknown_or_non_text_charset_falls_back_to_utf8(self):
        for charset in ('foo', 'base64', 'rot13', 'idna'):
            with self.subTest(charset=charset):
                self.assertIn('héllo', webtool.render_page('https://e.org/', f'text/plain; charset={charset}', 'héllo'.encode(), limit=50))

    def test_only_web_urls_are_fetched(self):
        for url in ('file:///etc/passwd', 'ftp://e.org/x', 'gopher://e.org', 'https:///nohost', 'e.org'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                webtool.check_url(url)
        self.assertEqual(webtool.check_url('https://e.org/x?q=1'), 'https://e.org/x?q=1')


class SearchTests(unittest.TestCase):
    def test_results_are_numbered_with_url_and_snippet(self):
        payload = {'results': [{'title': 'A', 'url': 'https://a.org', 'content': 'first  hit'},
                               {'title': 'B', 'url': 'https://b.org'},
                               {'title': 'C', 'url': 'https://c.org', 'content': 'third'}]}
        self.assertEqual(webtool.format_results(payload, 2), '1. A\n   https://a.org\n   first hit\n2. B\n   https://b.org')
        self.assertEqual(webtool.format_results({'results': []}, 5), 'No results.')


if __name__ == '__main__':
    unittest.main()
