"""Web tools of the research zone: search and fetch as plain text.

  webtool.py search QUERY [--n 8]
  webtool.py fetch URL [--limit 20000] [--max-bytes 3000000]

Runs in a throwaway container on the gflo-research network (docs/operations.md, "Research zone"): SearXNG answers
searches, every page comes through the egress proxy, which refuses private destinations. The controller passes the
printed text to a model; nothing else crosses between zones.
"""
import argparse
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from html.parser import HTMLParser

PROXY = os.environ.get('WEBTOOL_PROXY', 'http://egress:3128')
SEARXNG = os.environ.get('WEBTOOL_SEARXNG', 'http://searxng:8080')
MAX_BYTES = 3_000_000
AGENT = 'Mozilla/5.0 (X11; Linux x86_64) gflo-research/1'
SKIP = {'script', 'style', 'noscript', 'template', 'svg', 'head'}
BLOCK = {'p', 'div', 'br', 'li', 'tr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'pre', 'section', 'article', 'header',
         'footer', 'nav', 'table', 'ul', 'ol', 'dt', 'dd', 'blockquote', 'title', 'main', 'aside', 'form', 'hr'}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.parts, self.skip, self.in_title = [], [], 0, False

    def handle_starttag(self, tag, attrs):
        if tag == 'title':
            self.in_title = True
        elif tag in SKIP:
            self.skip += 1
        if tag in BLOCK:
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag == 'title':
            self.in_title = False
        elif tag in SKIP and self.skip:
            self.skip -= 1
        if tag in BLOCK:
            self.parts.append('\n')

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)
        elif not self.skip:
            self.parts.append(data)


def html_text(html):
    """(title, text): visible text, one line per block, whitespace collapsed."""
    parser = _Text()
    parser.feed(html)
    parser.close()
    lines = (re.sub(r'\s+', ' ', line).strip() for line in ''.join(parser.parts).split('\n'))
    return re.sub(r'\s+', ' ', ''.join(parser.title)).strip(), '\n'.join(line for line in lines if line)


def check_url(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        raise ValueError(f'only http and https URLs with a host can be fetched: {url!r}')
    return url


def render_page(url, content_type, body, limit):
    kind = (content_type or '').split(';')[0].strip().lower()
    charset = re.search(r'charset=([\w-]+)', content_type or '')
    try:
        raw = body.decode(charset.group(1) if charset else 'utf-8', errors='replace')
    except (LookupError, UnicodeError):  # unknown or non-text charset (idna raises UnicodeError) (a page can declare anything): read it as utf-8
        raw = body.decode('utf-8', errors='replace')
    if kind in ('text/html', 'application/xhtml+xml'):
        title, text = html_text(raw)
    elif kind.startswith('text/') or kind in ('application/json', 'application/xml') or kind.endswith('+json'):
        title, text = '', raw.strip()
    else:
        return f'URL: {url}\n\n[{kind or "unknown type"}: not text, not shown]'
    if len(text) > limit:
        text = text[:limit] + f'\n[cut at {limit} characters of {len(text)}]'
    return f'URL: {url}\n' + (f'Title: {title}\n' if title else '') + '\n' + text


def opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({'http': PROXY, 'https': PROXY}))


def fetch(url, limit, max_bytes=MAX_BYTES):
    request = urllib.request.Request(check_url(url), headers={'User-Agent': AGENT, 'Accept': 'text/html,text/plain,*/*;q=0.5'})
    with opener().open(request, timeout=25) as response:
        check_url(response.geturl())
        return render_page(response.geturl(), response.headers.get('Content-Type', ''), response.read(max_bytes), limit)


def format_results(payload, n):
    lines = []
    for number, hit in enumerate(payload.get('results', [])[:n], 1):
        lines += [f'{number}. {hit.get("title", "").strip()}', f'   {hit.get("url", "")}']
        if hit.get('content'):
            lines.append('   ' + re.sub(r'\s+', ' ', hit['content']).strip())
    return '\n'.join(lines) or 'No results.'


def search(query, n):
    url = f'{SEARXNG}/search?' + urllib.parse.urlencode({'q': query, 'format': 'json'})
    no_proxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # SearXNG is inside the zone
    with no_proxy.open(urllib.request.Request(url, headers={'User-Agent': AGENT}), timeout=40) as response:
        return format_results(json.load(response), n)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    s = sub.add_parser('search')
    s.add_argument('query')
    s.add_argument('--n', type=int, default=8)
    f = sub.add_parser('fetch')
    f.add_argument('url')
    f.add_argument('--limit', type=int, default=20000)
    f.add_argument('--max-bytes', type=int, default=MAX_BYTES, help='bytes read from the response (oracles only)')
    args = parser.parse_args()
    try:
        print(search(args.query, args.n) if args.command == 'search' else fetch(args.url, args.limit, args.max_bytes))
    except (ValueError, OSError) as error:  # refusals by the proxy arrive as HTTP 403 (an OSError)
        print(f'webtool: {error}', file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()
