#!/usr/bin/env python3
"""
arXiv 新着ボード用のデータを作るスクリプト（GitHub Actions が毎日実行します）

  data/daily.json  … その日に公開された論文（arXiv 公式 RSS）
  data/random.json … ランダムな過去の論文のストック（ページが毎回ここから50件選ぶ）

分野を変えたいときは下の CATS を書き換えてください（例：["math.NT", "math.AG"]）。
"""
import json
import os
import random
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

CATS = ["math.NT"]
RANDOM_POOL = 300            # ランダム枠のストック数
RANDOM_FROM_YEAR = 1995      # ランダム枠はこの年以降から選ぶ

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
UA = {"User-Agent": "arxiv-board/3.0 (github actions; lab display)"}


def http_get(url, tries=3):
    err = None
    for i in range(tries):
        if i:
            time.sleep(10 * i)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            err = e
    raise err


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_rss(xml_bytes):
    root = ET.fromstring(xml_bytes)
    channel = next((c for c in root.iter() if _local(c.tag) == "channel"), root)
    feed_date = ""
    for c in channel:
        if _local(c.tag) in ("pubDate", "lastBuildDate") and c.text:
            feed_date = c.text.strip()
            break
    papers = []
    for item in root.iter():
        if _local(item.tag) != "item":
            continue
        d = {"cats": []}
        for c in item:
            name, text = _local(c.tag), (c.text or "").strip()
            if name == "category":
                d["cats"].append(text)
            elif name in ("title", "link", "description", "creator", "announce_type", "pubDate"):
                d[name] = text
        desc = d.get("description", "")
        m = re.search(r"arXiv:(\S+)", desc)
        arxiv_id = re.sub(r"v\d+$", "", m.group(1)) if m else ""
        abstract = re.sub(r"^.*?Abstract:\s*", "", desc, flags=re.S)
        link = d.get("link", "")
        if not link.startswith("http") and arxiv_id:
            link = f"https://arxiv.org/abs/{arxiv_id}"
        link = link.replace("http://", "https://")
        papers.append({
            "id": arxiv_id,
            "title": re.sub(r"\s+", " ", d.get("title", "")),
            "authors": re.sub(r"\s+", " ", d.get("creator", "")),
            "abstract": re.sub(r"\s+", " ", abstract).strip(),
            "type": d.get("announce_type", "new"),
            "cats": d["cats"],
            "link": link,
            "pdf": link.replace("/abs/", "/pdf/") if "/abs/" in link else "",
        })
        if not feed_date and d.get("pubDate"):
            feed_date = d["pubDate"]
    date_iso = ""
    try:
        date_iso = parsedate_to_datetime(feed_date).date().isoformat()
    except Exception:  # noqa: BLE001
        pass
    return {"date": date_iso, "papers": papers}


def parse_api(xml_bytes):
    root = ET.fromstring(xml_bytes)
    out = []
    for en in root:
        if _local(en.tag) != "entry":
            continue
        d = {"authors": [], "pdf": "", "cats": []}
        for c in en:
            name, text = _local(c.tag), (c.text or "").strip()
            if name in ("id", "title", "summary", "published"):
                d[name] = text
            elif name == "author":
                n = next((x.text for x in c if _local(x.tag) == "name"), "")
                if n:
                    d["authors"].append(n.strip())
            elif name == "link" and c.get("title") == "pdf":
                d["pdf"] = c.get("href", "")
            elif name == "primary_category":
                d["cats"].insert(0, c.get("term", ""))
            elif name == "category" and c.get("term"):
                d["cats"].append(c.get("term"))
        link = d.get("id", "").replace("http://", "https://")
        m = re.search(r"/abs/(.+?)(v\d+)?$", link)
        out.append({
            "id": m.group(1) if m else "",
            "title": re.sub(r"\s+", " ", d.get("title", "")),
            "authors": ", ".join(d["authors"]),
            "abstract": re.sub(r"\s+", " ", d.get("summary", "")),
            "type": "random",
            "year": d.get("published", "")[:4],
            "cats": list(dict.fromkeys(d["cats"])),
            "link": re.sub(r"v\d+$", "", link),
            "pdf": (d["pdf"] or link.replace("/abs/", "/pdf/")).replace("http://", "https://"),
        })
    return out


def load_json(name):
    try:
        with open(os.path.join(DATA, name), encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return None


def save_json(name, obj):
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, name), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))


def update_daily():
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    prev = load_json("daily.json")
    try:
        res = parse_rss(http_get("https://rss.arxiv.org/rss/" + "+".join(CATS)))
    except Exception as e:  # noqa: BLE001
        print("daily: 取得失敗", e)
        return
    if res["papers"]:
        res.update(stale=False, cats=CATS, fetched=now)
        save_json("daily.json", res)
        print(f"daily: {res['date']} {len(res['papers'])}件")
    elif prev and prev.get("cats") == CATS:
        # 土日など公開のない日は前回分を残す
        prev.update(stale=True, fetched=now)
        save_json("daily.json", prev)
        print("daily: 本日の公開なし（前回分を表示）")
    else:
        res.update(stale=False, cats=CATS, fetched=now)
        save_json("daily.json", res)


def update_random():
    query = " OR ".join(f"cat:{c}" for c in CATS)
    now = time.gmtime()
    months = [(y, m) for y in range(RANDOM_FROM_YEAR, now.tm_year + 1) for m in range(1, 13)
              if (y, m) < (now.tm_year, now.tm_mon)]
    picked, seen = [], set()
    for _ in range(RANDOM_POOL // 5 * 2):
        if len(picked) >= RANDOM_POOL:
            break
        y, m = random.choice(months)
        last = [31, 29 if y % 4 == 0 else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
        q = f"({query}) AND submittedDate:[{y}{m:02d}010000 TO {y}{m:02d}{last}2359]"
        url = "https://export.arxiv.org/api/query?" + urllib.parse.urlencode({"search_query": q, "max_results": 200})
        time.sleep(3.2)                      # arXiv の利用ルール：3秒以上あける
        try:
            papers = parse_api(http_get(url))
        except Exception as e:  # noqa: BLE001
            print("random: 取得失敗", y, m, e)
            continue
        papers = [p for p in papers if p["id"] and p["id"] not in seen]
        for p in random.sample(papers, min(5, len(papers))):
            seen.add(p["id"])
            picked.append(p)
    if len(picked) >= 50:
        random.shuffle(picked)
        save_json("random.json", {"cats": CATS, "papers": picked,
                                  "fetched": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        print(f"random: {len(picked)}件")
    else:
        print("random: 集まらなかったので前回分を残します")


if __name__ == "__main__":
    update_daily()
    if "--daily-only" not in sys.argv:
        update_random()
