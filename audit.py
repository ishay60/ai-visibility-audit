"""AI-visibility mini-audit: can AI search crawlers reach a site, and what do they find there?

Usage: python audit.py https://example.com [--max-pages 50] [--db audit.db]
Standard library only.
"""
import argparse
import gzip
import json
import sqlite3
import sys
import xml.etree.ElementTree as ET
from collections import deque
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import urldefrag, urljoin, urlparse
from urllib.request import Request, urlopen
from urllib.robotparser import RobotFileParser

# The two robots.txt tokens OpenAI documents: https://developers.openai.com/api/docs/bots
AI_BOTS = ("OAI-SearchBot", "GPTBot")
USER_AGENT = "ai-visibility-audit/0.1 (+https://github.com/ishay60/ai-visibility-audit)"
TIMEOUT = 10


def fetch(url):
    """Return (status, content_type, body_bytes). Never raises on HTTP/network errors."""
    try:
        with urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=TIMEOUT) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read()
    except HTTPError as e:
        return e.code, "", b""
    except (URLError, OSError, ValueError) as e:
        print(f"  ! {url}: {e}", file=sys.stderr)
        return 0, "", b""


# ---------- Step 1: robots.txt ----------

def read_robots(site):
    """Return (RobotFileParser, status). RFC 9309: 4xx = all allowed, 5xx/unreachable = all disallowed."""
    status, _, body = fetch(urljoin(site, "/robots.txt"))
    rp = RobotFileParser()
    # ponytail: stdlib robotparser is first-match, not Google/OpenAI longest-match;
    # fine for a site-root check, swap for a spec parser if per-path verdicts matter.
    if status == 200:
        rp.parse(body.decode("utf-8", "replace").splitlines())
        print("robots.txt: HTTP 200")
    elif 400 <= status < 500:
        rp.parse([])
        print(f"robots.txt: HTTP {status} (missing: all bots allowed)")
    else:
        rp.disallow_all = True
        print(f"robots.txt: HTTP {status} (unreachable: crawlers must assume everything is disallowed)")
    return rp, status


# ---------- Step 2: discover and parse pages ----------

def sitemap_urls(site, rp, limit):
    """URLs from robots.txt Sitemap: lines, else /sitemap.xml. Follows sitemap indexes."""
    queue = deque(rp.site_maps() or [urljoin(site, "/sitemap.xml")])
    seen, urls = set(), []
    while queue and len(urls) < limit:
        sm = queue.popleft()
        if sm in seen:
            continue
        seen.add(sm)
        status, _, body = fetch(sm)
        if status != 200:
            continue
        if body[:2] == b"\x1f\x8b":
            body = gzip.decompress(body)
        if b"<!DOCTYPE" in body or b"<!ENTITY" in body:  # sitemaps never need a DTD; refuse entity tricks
            continue
        try:
            root = ET.fromstring(body)
        except ET.ParseError:
            continue
        locs = [el.text.strip() for el in root.findall("./*/{*}loc") if el.text]  # skips image:loc
        if root.tag.endswith("sitemapindex"):
            queue.extend(locs)
        else:
            urls.extend(locs)
    return urls[:limit]


class PageParser(HTMLParser):
    """Collects title, meta description, h1-h6, JSON-LD blocks and links."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.description = None, None
        self.headings, self.jsonld, self.links = [], [], []
        self._capture, self._buf = None, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta" and (a.get("name") or "").lower() == "description":
            self.description = (a.get("content") or "").strip() or None
        elif tag == "a" and a.get("href"):
            self.links.append(a["href"])
        elif tag == "script" and (a.get("type") or "").lower().startswith("application/ld+json"):
            self._capture, self._buf = "jsonld", []
        elif (tag == "title" and self.title is None) or tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._capture, self._buf = tag, []

    def handle_data(self, data):
        if self._capture:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if not self._capture or tag != ("script" if self._capture == "jsonld" else self._capture):
            return
        raw = "".join(self._buf)
        text = " ".join(raw.split())
        if self._capture == "jsonld":
            self.jsonld.append(raw.strip())
        elif self._capture == "title":
            self.title = text or None
        elif text:
            self.headings.append((self._capture, text))
        self._capture = None


def jsonld_types(raw):
    """Return (valid, [@type, ...]) for one JSON-LD block, including @graph members."""
    try:
        data = json.loads(raw)
    except ValueError:
        return False, []
    items = data if isinstance(data, list) else [data]
    items = [n for i in items if isinstance(i, dict) for n in (i.get("@graph") or [i]) if isinstance(n, dict)]
    types = []
    for n in items:
        t = n.get("@type", [])
        types += t if isinstance(t, list) else [t]
    return True, [str(t) for t in types]


def crawl(site, rp, max_pages):
    """Yield (url, status, PageParser | None). Sitemap first, else BFS from the homepage."""
    host = urlparse(site).netloc
    from_sitemap = sitemap_urls(site, rp, max_pages)
    queue = deque(from_sitemap or [site])
    seen = set(queue)
    done = 0
    while queue and done < max_pages:
        url = queue.popleft()
        if not rp.can_fetch(USER_AGENT, url):  # be the polite crawler we're auditing for
            continue
        status, ctype, body = fetch(url)
        done += 1
        if status != 200:
            yield url, status, None
            continue
        if "html" not in ctype:  # PDFs, images: not pages
            continue
        p = PageParser()
        p.feed(body.decode("utf-8", "replace"))
        yield url, status, p
        if not from_sitemap:
            for href in p.links:
                link = urldefrag(urljoin(url, href))[0]
                if urlparse(link).netloc == host and link not in seen:
                    seen.add(link)
                    queue.append(link)


# ---------- Step 3: SQLite + queries ----------

SCHEMA = """
CREATE TABLE IF NOT EXISTS robots (site TEXT, bot TEXT, allowed INTEGER, robots_status INTEGER,
                                   PRIMARY KEY (site, bot));
CREATE TABLE IF NOT EXISTS pages  (url TEXT PRIMARY KEY, site TEXT, status INTEGER, title TEXT,
                                   meta_description TEXT, headings TEXT);
CREATE TABLE IF NOT EXISTS jsonld (page_url TEXT REFERENCES pages(url), valid INTEGER,
                                   types TEXT, raw TEXT);
"""

QUERIES = {
    "Pages with no structured data (no valid JSON-LD)": """
        SELECT url FROM pages p WHERE site = ? AND status = 200
          AND NOT EXISTS (SELECT 1 FROM jsonld j WHERE j.page_url = p.url AND j.valid = 1)
        ORDER BY url""",
    "Pages with no meta description": """
        SELECT url FROM pages WHERE site = ? AND status = 200
          AND meta_description IS NULL
        ORDER BY url""",
    "Duplicate titles": """
        SELECT title || '  (' || COUNT(*) || ' pages)' FROM pages
        WHERE site = ? AND status = 200 AND title IS NOT NULL
        GROUP BY title HAVING COUNT(*) > 1 ORDER BY COUNT(*) DESC""",
    "Duplicate meta descriptions": """
        SELECT substr(meta_description, 1, 80) || '  (' || COUNT(*) || ' pages)' FROM pages
        WHERE site = ? AND status = 200 AND meta_description IS NOT NULL
        GROUP BY meta_description HAVING COUNT(*) > 1 ORDER BY COUNT(*) DESC""",
}


def audit(site, db_path, max_pages):
    site = site if "://" in site else "https://" + site
    site = urljoin(site, "/")
    db = sqlite3.connect(db_path)
    db.executescript(SCHEMA)
    # Re-running replaces this site's previous results (keep "before" in a separate --db).
    db.execute("DELETE FROM jsonld WHERE page_url IN (SELECT url FROM pages WHERE site = ?)", (site,))
    db.execute("DELETE FROM pages WHERE site = ?", (site,))

    rp, robots_status = read_robots(site)
    for bot in AI_BOTS:
        allowed = rp.can_fetch(bot, site)
        print(f"  {bot:14} {'allowed' if allowed else 'BLOCKED'}")
        db.execute("INSERT OR REPLACE INTO robots VALUES (?,?,?,?)", (site, bot, int(allowed), robots_status))
    print(f"  sitemap: {', '.join(rp.site_maps() or []) or 'not declared in robots.txt (tried /sitemap.xml)'}")

    n = 0
    for url, status, p in crawl(site, rp, max_pages):
        n += 1
        print(f"  [{status}] {url}", file=sys.stderr)
        db.execute("INSERT OR REPLACE INTO pages VALUES (?,?,?,?,?,?)", (
            url, site, status, p and p.title, p and p.description,
            p and json.dumps(p.headings, ensure_ascii=False)))
        for raw in (p.jsonld if p else []):
            valid, types = jsonld_types(raw)
            db.execute("INSERT INTO jsonld VALUES (?,?,?,?)", (url, int(valid), json.dumps(types), raw))
    db.commit()
    print(f"\nCrawled {n} pages -> {db_path}")

    results = {}
    for name, sql in QUERIES.items():
        rows = [r[0] for r in db.execute(sql, (site,))]
        results[name] = rows
        print(f"\n{name}: {len(rows)}")
        for r in rows:
            print(f"  - {r}")
    db.close()
    return results


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("site", help="e.g. https://example.com")
    ap.add_argument("--max-pages", type=int, default=50)
    ap.add_argument("--db", default="audit.db")
    args = ap.parse_args()
    audit(args.site, args.db, args.max_pages)
