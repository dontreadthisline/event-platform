#!/usr/bin/env bash
# publish-docs.sh — 渲染书并把产物同步到 GitHub Pages 部署目录 docs/
# 后处理（根部署形态）：
#   1. 章节页/书首页内部的 ./index.html 链接 → ./book.html（根部署下 index.html 是落地页）
#   2. 侧栏书名 href="./" → ./book.html
#   3. back-to-landing 注入脚本的 ../landing.html → index.html（根部署下落地页在根）
#   4. 同步搜索索引中的序言路径，并校验搜索落点
# 用法: ./scripts/publish-docs.sh   （先 render 再同步；只同步不同步则跳过 render 不支持）
set -euo pipefail
cd "$(dirname "$0")/.."

QUARTO_BIN="${QUARTO_BIN:-quarto}"
if ! command -v "$QUARTO_BIN" >/dev/null 2>&1; then
  echo "错误: 未找到 quarto。安装: brew install quarto" >&2
  exit 1
fi

cd docs-book
"$QUARTO_BIN" render
cd ..

# ---- 产物验证 ---------------------------------------------------------------
pages=$({ ls docs-book/book/*.html 2>/dev/null || true; } | wc -l | tr -d ' ')
if [ "$pages" -ne 13 ]; then
  echo "错误: 预期封面、概述和 11 章，实际 $pages 页" >&2
  exit 1
fi
echo "页面数: $pages ✓"

cdn=$({ grep -rlE 'https://cdn|https://unpkg|https://jsdelivr' docs-book/book/*.html 2>/dev/null || true; } | wc -l | tr -d ' ')
if [ "$cdn" -ne 0 ]; then
  echo "错误: 发现 $cdn 个页面引用外网 CDN" >&2
  exit 1
fi
echo "零外网 CDN 引用 ✓"

for asset in katex.min.js katex.min.css LICENSE.txt fonts/OFL.txt; do
  if [ ! -s "docs-book/book/resources/libs/katex/$asset" ]; then
    echo "错误: 随书 KaTeX 缺少 $asset" >&2
    exit 1
  fi
done

# ---- 同步到 docs/（GitHub Pages 根部署目录）--------------------------------
# 注意: docs/openapi.json 是版本化的 OpenAPI 契约（export_openapi.py 导出），
# 与书页共存于 docs/，选择性清理时必须保留
rm -rf docs/0*.html docs/book.html docs/index.html docs/search.json docs/site_libs docs/resources
mkdir -p docs
cp docs-book/book/0*.html docs-book/book/index.html docs-book/book/search.json docs/
mv docs/index.html docs/book.html
cp -R docs-book/book/site_libs docs-book/book/resources docs/
cp docs-book/landing.html docs/index.html
if [ ! -f docs/openapi.json ]; then
  echo "警告: docs/openapi.json 缺失（契约由 uv run python -m event_platform.api.export_openapi 导出）" >&2
fi

# ---- 根部署后处理 -----------------------------------------------------------
python3 - <<'PY'
import glob, json, re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

for path in glob.glob('docs/*.html'):
    if path.endswith('index.html'):
        continue  # 保留落地页自身的导航
    s = open(path).read()
    orig = s
    # 书首页链接: 侧栏"关于这本书" / 分页 prev / <link rel=prev> / 侧栏书名
    s = s.replace('href="./index.html"', 'href="./book.html"')
    s = re.sub(r'<a href="\./">([^<]+)</a>[ \t]*$', r'<a href="./book.html">\1</a>', s, flags=re.M)
    # back-to-landing 注入脚本: 本地预览的 ../landing.html → 根部署的 index.html
    s = s.replace("a.href = '../landing.html';", "a.href = 'index.html';")
    if s != orig:
        open(path, 'w').write(s)
        print(f"post-processed: {path}")

class Anchors(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.ids = set()
        self.feed(page.read_text(encoding="utf-8"))
        self.close()

    def handle_starttag(self, tag, attrs):
        if anchor := dict(attrs).get("id"):
            self.ids.add(anchor)


root = Path("docs")
anchors = {p.name: Anchors(p).ids for p in root.glob("*.html") if p.name != "index.html"}
index = root / "search.json"
items = json.loads(index.read_text(encoding="utf-8"))
indexed = set()
for item in items:
    for field in ("href", "objectID"):
        url = urlsplit(item[field])
        page = url.path.removeprefix("./")
        if page == "index.html":
            page = "book.html"
            item[field] = url._replace(path=page).geturl()
        if url.scheme or url.netloc or page not in anchors or (
            url.fragment and unquote(url.fragment) not in anchors[page]
        ):
            raise SystemExit(f"搜索目标无效: {field}={item[field]}")
        if field == "href":
            indexed.add(page)
if missing := anchors.keys() - indexed:
    raise SystemExit(f"缺少搜索记录: {sorted(missing)}")
index.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(f"搜索目标校验通过: {len(items)} 条，{len(indexed)} 页")
PY

# ---- 链接完整性检查 ---------------------------------------------------------
python3 - <<'PY'
import glob, os, re, sys

bad = []
for path in glob.glob('docs/*.html'):
    base = os.path.dirname(path)
    for m in re.finditer(r'href="(\./[^"#]+|[^:"#][^"#]*)"', open(path).read()):
        href = m.group(1)
        if href.startswith(('http', 'mailto:', 'data:')):
            continue
        target = href.lstrip('./') if href.startswith('./') else href
        if not os.path.exists(os.path.join(base, target)):
            bad.append((path, href))
if bad:
    print("死链检查失败:")
    for p, h in bad:
        print(f"  {p} -> {h}")
    sys.exit(1)
print("链接完整性 ✓ (docs/ 内全部相对链接可达)")
PY

echo "发布完成: docs/index.html (落地页) · docs/book.html (书首页)"
