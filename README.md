# ai-visibility-audit

People now search and shop through AI assistants. If ChatGPT's crawlers can't reach a site, or find pages without titles, descriptions or structured data, the brand is hard for the assistant to understand and recommend. This script checks a site the way those crawlers see it: raw HTML, no JavaScript.

```bash
python audit.py https://example.com            # standard library only, Python 3.9+
python audit.py https://example.com --max-pages 100 --db example.db
python test_audit.py                            # end-to-end check against a local fixture site
```

## What it checks

1. **robots.txt.** Checks whether `OAI-SearchBot` and `GPTBot` may crawl the site. These are the two tokens [OpenAI documents](https://developers.openai.com/api/docs/bots). A missing robots.txt (4xx) means both are allowed; an unreachable one (5xx or network error) means neither is, per [RFC 9309](https://www.rfc-editor.org/rfc/rfc9309).
2. **Crawl.** Reads the sitemap: either the one robots.txt declares or `/sitemap.xml`, following sitemap indexes. If there is no sitemap, it follows same-site links from the homepage. It respects robots.txt itself.
3. **Per page.** Extracts the title, meta description, h1–h6 headings and every JSON-LD block, including whether the block parses and which `@type`s it contains.
4. **SQLite.** Stores the results in three tables (`robots`, `pages`, `jsonld`) and runs these queries:
   - pages with no valid structured data
   - pages with no meta description
   - duplicate titles
   - duplicate meta descriptions

## Results

| Site | robots.txt | Sitemap | Pages | No JSON-LD | Duplicate titles | Duplicate descriptions |
|---|---|---|---|---|---|---|
| [ishayrosengarten.com](results/portfolio-before.txt) (before) | missing (all allowed) | none (followed links) | 8 | 8 / 8 | 0 | 0 |
| [limy.ai](results/limy.txt) (first 40 sitemap URLs) | present, both bots allowed | yes | 40 | 38 / 40 | 28 pages share one | 33 pages share one |

## How I evaluated it

I checked 10 findings by hand against the live sites, using `curl` and the page source.

| # | Finding | Checked how | Result |
|---|---|---|---|
| 1 | limy.ai `/careers/fde` has the default Framer title | `<title>` in the HTML | ✅ correct |
| 2 | limy.ai `/about` has the same title | `<title>` in the HTML | ✅ correct |
| 3 | limy.ai `/llm_blog/aeo-vs-seo` has the same title | `<title>` in the HTML | ✅ correct |
| 4 | limy.ai homepage has JSON-LD (`Organization`, `WebSite`, `WebApplication`) | `ld+json` block in the HTML | ✅ correct |
| 5 | limy.ai sitemap lists `/404`, which returns HTTP 404 | the status code | ✅ correct, but not shown in the report yet |
| 6 | limy.ai allows GPTBot and OAI-SearchBot | robots.txt: `User-agent: *` / `Allow: /` | ✅ correct |
| 7 | limy.ai `/blog` has no JSON-LD | 0 `ld+json` blocks | ✅ correct |
| 8 | limy.ai `/careers/fde` has the shared meta description | `<meta name="description">` | ✅ correct |
| 9 | Portfolio has no robots.txt | `/robots.txt` returns 404 | ✅ correct |
| 10 | Portfolio `/work/mcpolyglot` has no JSON-LD | 0 `ld+json` blocks | ✅ correct |

**What it got wrong.** The first version reported "0 pages missing a meta description" on limy.ai. That is true, but it hides that 33 pages share the same description. I added the duplicate-descriptions query after checking the result by hand.

**Known limits.**
- It reads raw HTML only, so JSON-LD injected by JavaScript is missed. That is also what crawlers that don't run JavaScript see.
- Python's robots.txt parser uses the first matching rule, not the longest, which matters only for per-path verdicts.
- It crawls sequentially and stops at `--max-pages`.

## Next

- Report sitemap URLs that don't return 200.
- Add the JSON-LD to the portfolio and re-run it for the "after".
- Point an agent at the database ([mcpolyglot](https://github.com/ishay60/mcpolyglot)), so it can answer "which pages have no structured data?"
