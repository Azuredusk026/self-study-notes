"""Validate structural invariants and registered assets without prose scoring."""
import argparse
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import unquote
from audit import inspect


def validate(root):
    root = root.resolve()
    kb = root / "知识库"
    pages = sorted(p for p in kb.glob("*/*.md") if p.parent.name not in ("assets", "examples"))
    keys = {p.relative_to(kb).as_posix()[:-3]: p for p in pages}
    errors = []
    facts = [inspect(p, root) for p in pages]
    headings_by_page = {
        fact['path'].removeprefix('知识库/')[:-3]: {h['title'] for h in fact['headings']}
        for fact in facts
    }
    for fact in facts:
        text = (root / fact['path']).read_text(encoding='utf-8-sig')
        lines = text.splitlines()
        for index, heading in enumerate(fact['headings']):
            if heading['level'] < 2:
                continue
            end = fact['headings'][index + 1]['line'] - 1 if index + 1 < len(fact['headings']) else len(lines)
            next_level = fact['headings'][index + 1]['level'] if index + 1 < len(fact['headings']) else 0
            if next_level <= heading['level'] and not '\n'.join(lines[heading['line']:end]).strip():
                errors.append(f"空标题章节 {fact['path']}:{heading['line']}")
        previous = 0
        for h in fact["headings"]:
            if previous and h["level"] > previous + 1:
                errors.append(f"标题跨级 {fact['path']}:{h['line']}")
            previous = h["level"]
        if fact["unclosed_fence"]:
            errors.append(f"围栏未闭合 {fact['path']}")
        for link in fact["wiki_links"]:
            page, separator, section = link.partition("#")
            key = (page or fact['path'][:-3]).removeprefix("知识库/")
            if key not in keys:
                errors.append(f"双链缺失 {fact['path']} -> {link}")
            elif separator and section not in headings_by_page[key]:
                errors.append(f"章节缺失 {fact['path']} -> {link}")
    image_users = {}
    skill_docs = [p for p in (root / "skills").rglob("*.md") if 'node_modules' not in p.parts]
    for p in [root / "README.md", root / "AGENTS.md", *pages, *skill_docs]:
        text = p.read_text(encoding="utf-8-sig")
        # Exclude examples in fences before validating prose links.
        text = re.sub(r"^```.*?^```\s*$", "", text, flags=re.M | re.S)
        for match in re.finditer(r"(!?)\[([^\[\]\n]*)\]\(([^)\n]+)\)", text):
            image, _, raw = match.groups()
            raw = raw.strip("<>")
            if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", raw):
                continue
            raw = unquote(raw.split("#")[0])
            if not raw:
                continue
            target = (p.parent / raw).resolve()
            if not target.is_file():
                errors.append(f"本地链接缺失 {p.relative_to(root)} -> {raw}")
            if image:
                image_users.setdefault(target, []).append(p)
    registry_path = kb / "assets/registry.json"
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    registered = {}
    ids = set()
    for asset in registry["assets"]:
        key = asset["asset_id"]
        if key in ids:
            errors.append(f"资产ID重复 {key}")
        ids.add(key)
        target = (registry_path.parent / asset["local_path"]).resolve()
        registered[target] = asset
        if registry_path.parent.resolve() not in target.parents:
            errors.append(f"资产路径越界 {key}")
        if not target.is_file():
            errors.append(f"资产缺失 {key}")
        elif hashlib.sha256(target.read_bytes()).hexdigest() != asset["sha256"]:
            errors.append(f"资产哈希不一致 {key}")
        if not asset.get("caption") or not asset.get("license") or not asset.get("author"):
            errors.append(f"资产元数据不足 {key}")
        if target not in image_users:
            errors.append(f"资产未引用 {key}")
        for article in asset.get("article_usage", []):
            if article not in keys or keys[article] not in image_users.get(target, []):
                errors.append(f"资产使用登记不一致 {key} -> {article}")
    for target in image_users:
        if target not in registered:
            errors.append(f"图片未登记 {target}")
    formal = [p for p in pages if p.parent.name != "00_知识库说明"]
    readme = (root / "README.md").read_text(encoding="utf-8-sig")
    count = re.search(r"共 (\d+) 篇", readme)
    if not count or int(count.group(1)) != len(formal):
        errors.append("README计数不一致")
    knowledge_map = (kb / "00_知识库说明/知识地图.md").read_text(encoding="utf-8-sig")
    for p in formal:
        key = p.relative_to(kb).as_posix()[:-3]
        if key not in knowledge_map:
            errors.append(f"地图漏收 {key}")
    matrix_path = root / "skills/kb-structure-audit/article-quality-matrix.json"
    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    matrix_paths = [record["path"] for record in matrix]
    expected_paths = {p.relative_to(root).as_posix() for p in pages}
    if len(matrix_paths) != len(set(matrix_paths)) or set(matrix_paths) != expected_paths:
        errors.append("质量矩阵路径缺失、重复或过期")
    for record in matrix:
        if "Title" not in record["quality_matrix"]:
            errors.append(f"标题维度缺失 {record['path']}")
        if record.get("title_review") not in (None, "PASS", "REWRITE", "SPLIT", "OVERVIEW"):
            errors.append(f"标题审查状态无效 {record['path']}")
        if "Information Architecture" not in record["quality_matrix"]:
            errors.append(f"信息架构维度缺失 {record['path']}")
        if record.get("category_review") not in (None, "PASS", "RECLASSIFY", "SPLIT", "MERGE", "CREATE", "OVERVIEW"):
            errors.append(f"目录审查状态无效 {record['path']}")
    renames_path = root / "skills/kb-structure-audit/rename-map.json"
    renames = json.loads(renames_path.read_text(encoding="utf-8"))["renames"]
    for rename in renames:
        current = rename["current_path"]
        if current not in keys:
            errors.append(f"命名映射目标缺失 {current}")
        else:
            fact = next(item for item in facts if item["path"] == keys[current].relative_to(root).as_posix())
            titles = [heading["title"] for heading in fact["headings"] if heading["level"] == 1]
            if titles != [rename["current_title"]] or keys[current].stem != rename["current_title"]:
                errors.append(f"已采用命名的H1与文件名不一致 {current}")
        if rename["previous_path"] in keys:
            errors.append(f"命名映射原路径仍为重复文章 {rename['previous_path']}")
    categories_path = root / "skills/kb-structure-audit/category-review.json"
    categories = json.loads(categories_path.read_text(encoding="utf-8"))
    categories_paths = [record["path"] for record in categories["articles"]]
    if len(categories_paths) != len(set(categories_paths)) or set(categories_paths) != expected_paths:
        errors.append("目录审查的逐篇路径缺失、重复或过期")
    actual_domains = {p.parent.name for p in pages}
    category_names = [record["domain"] for record in categories["domains"]]
    if len(category_names) != len(set(category_names)) or set(category_names) != actual_domains:
        errors.append("目录使命登记缺失或重复")
    for domain in categories["domains"]:
        actual_count = sum(p.parent.name == domain["domain"] for p in pages)
        if not domain.get("domain_mission") or domain["article_count"] != actual_count:
            errors.append(f"目录使命或计数不一致 {domain['domain']}")
    for article in categories["articles"]:
        if Path(article["path"]).parent.name != article["current_domain"]:
            errors.append(f"目录审查当前归属不一致 {article['path']}")
    return {"formal_articles": len(formal), "support_pages": len(pages)-len(formal),
            "registered_images": len(registered), "errors": errors,
            "quality_matrix_pages": len(matrix), "rename_targets": len(renames),
            "category_domains": len(category_names), "category_articles": len(categories_paths),
            "writing_candidates": sum(len(r["writing_candidates"]) for r in facts),
            "scope": "静态不变量；写作质量和技术断言需原文复读及证据核验"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    result = validate(args.root)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(bool(result["errors"]))
