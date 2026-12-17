"""End-to-end check against a local fixture site. Run: python test_audit.py"""
import functools
import http.server
import pathlib
import sqlite3
import tempfile
import threading

import audit

PAGES = {
    "robots.txt": "User-agent: GPTBot\nDisallow: /\n\nUser-agent: *\nDisallow: /private\n\nSitemap: {base}/sitemap.xml\n",
    "sitemap.xml": '<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                   "<sitemap><loc>{base}/pages.xml</loc></sitemap></sitemapindex>",
    "pages.xml": '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                 "<url><loc>{base}/index.html</loc></url><url><loc>{base}/about.html</loc></url>"
                 "<url><loc>{base}/blog.html</loc></url><url><loc>{base}/private/x.html</loc></url></urlset>",
    "index.html": '<html><head><title>Home</title><meta name="description" content="Hi">'
                  '<script type="application/ld+json">{"@context":"https://schema.org","@graph":'
                  '[{"@type":"Person"},{"@type":"WebSite"}]}</script></head><body><h1>Hello</h1></body></html>',
    "about.html": "<html><head><title>Same</title></head><body><h1>About</h1><h2>Me</h2>"
                  '<script type="application/ld+json">{not json</script></body></html>',
    "blog.html": '<html><head><title>Same</title><meta name="description" content="Blog"></head></html>',
    "private/x.html": "<html><head><title>Secret</title></head></html>",
}


def test_audit():
    with tempfile.TemporaryDirectory() as root:
        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *a):
                pass

        handler = functools.partial(Quiet, directory=root)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        base = f"http://127.0.0.1:{server.server_port}"
        for name, body in PAGES.items():
            path = pathlib.Path(root, name)
            path.parent.mkdir(exist_ok=True)
            path.write_text(body.replace("{base}", base))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        db = str(pathlib.Path(root, "t.db"))
        try:
            r = audit.audit(base, db, max_pages=50)
        finally:
            server.shutdown()

        con = sqlite3.connect(db)
        assert dict(con.execute("SELECT bot, allowed FROM robots")) == {"OAI-SearchBot": 1, "GPTBot": 0}
        urls = {u for (u,) in con.execute("SELECT url FROM pages")}
        assert urls == {f"{base}/index.html", f"{base}/about.html", f"{base}/blog.html"}, urls  # /private skipped
        types = con.execute("SELECT types FROM jsonld WHERE valid = 1").fetchone()[0]
        assert types == '["Person", "WebSite"]', types
        heads = con.execute("SELECT headings FROM pages WHERE url LIKE '%about%'").fetchone()[0]
        assert heads == '[["h1", "About"], ["h2", "Me"]]', heads

        assert r["Pages with no structured data (no valid JSON-LD)"] == [f"{base}/about.html", f"{base}/blog.html"]
        assert r["Pages with no meta description"] == [f"{base}/about.html"]
        assert r["Duplicate titles"] == ["Same  (2 pages)"]
        assert r["Duplicate meta descriptions"] == []
    print("\nOK")


if __name__ == "__main__":
    test_audit()
