#!/usr/bin/env python3
"""
健保署第九節抗癌瘤藥物更新檢測 + 自動下載 PDF

策略：
1. 多重備援抓取網頁，找出更新日期
2. 比對基準＝線上 App 畫面上的 data-date（讀不到才退回 CURRENT_DATA_DATE 常數）
3. 若有更新，找出 PDF 下載連結並下載到 artifact
4. 寫入 GITHUB_OUTPUT 讓 workflow 後續步驟接手
"""
import os
import re
import sys
import time
import urllib.request
import urllib.error
import urllib.parse

# 比對基準的「退路」。正常情況下基準是 App 線上頁面自己的 data-date（見 fetch_app_data_date），
# 只有讀不到 App 時才用這個常數，所以它落後時後果是誤報、不是漏報。
CURRENT_DATA_DATE = "115.11.23"
TARGET_URL = "https://www.nhi.gov.tw/ch/cp-7593-ad2a9-3397-1.html"
# 線上 App（比對基準的單一真相）。見專案文件 claude/nhi-watch-endpoint.md：
# 「端點不記錄任何 App 目前用什麼版本，比對請各 App 拿自己畫面上的資料日期去做」。
APP_URL = "https://cc.selaginella.io/drug/"

STRATEGIES = [
    {"name": "直連 (Chrome)", "url": TARGET_URL,
     "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"},
    {"name": "直連 (Safari)", "url": TARGET_URL,
     "ua": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"},
    {"name": "r.jina.ai 代理", "url": f"https://r.jina.ai/{TARGET_URL}",
     "ua": "Mozilla/5.0"},
    {"name": "Google Cache", "url": f"https://webcache.googleusercontent.com/search?q=cache:{TARGET_URL}",
     "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"},
    {"name": "Wayback Machine", "url": f"https://web.archive.org/web/2024id_/{TARGET_URL}",
     "ua": "Mozilla/5.0"},
]

DEFAULT_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
    "Accept-Encoding": "gzip, deflate",
    "Cache-Control": "no-cache",
}

def fetch(url, ua, timeout=25, return_bytes=False):
    headers = dict(DEFAULT_HEADERS)
    headers["User-Agent"] = ua
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            import gzip
            raw = gzip.decompress(raw)
        if return_bytes:
            return raw
        return raw.decode("utf-8", errors="replace")

def extract_chap9_date(text):
    patterns = [
        (r'第九節[\s　]*抗癌瘤藥物[\s　]*\(([\d.]+)\s*更新\)', "標題日期"),
        (r'抗癌瘤藥物[^(\n]{0,30}\(([\d.]+)\s*更新\)', "模糊匹配"),
        (r'chap9_(\d{7,8})', "PDF 檔名"),
    ]
    for pattern, name in patterns:
        m = re.search(pattern, text)
        if m:
            v = m.group(1)
            if re.match(r'^\d{7,8}$', v):
                if len(v) == 7:
                    yy, mm, dd = v[:3], v[3:5], v[5:7]
                    v = f"{yy}.{int(mm)}.{int(dd)}"
                else:
                    yy, mm, dd = v[:4], v[4:6], v[6:8]
                    v = f"{int(yy[1:])}.{int(mm)}.{int(dd)}"
            print(f"    ({name}) 找到: {v}")
            return v
    return None

def extract_pdf_url(html, page_url):
    """從 HTML 中找第九節抗癌瘤藥物的 PDF 下載連結
    
    健保署的 HTML 結構大致為:
    第九節 抗癌瘤藥物(115.4.23更新) ... <a href="..chap9_1150423.pdf">pdf</a>
    或者:
    第九節 抗癌瘤藥物(115.4.23更新) ... <a href="/ch/dl-XXXXX-...pdf">pdf</a>
    """
    # 找第九節附近的內容
    idx = html.find("第九節")
    if idx < 0:
        return None
    # 抓第九節到下一個「第十節」之間的內容
    end_idx = html.find("第十節", idx)
    if end_idx < 0:
        end_idx = idx + 5000  # 如果找不到第十節，抓 5000 字
    section = html[idx:end_idx]
    
    # 找 PDF 連結
    # pattern 1: chap9_NNNNNNN.pdf
    m = re.search(r'href=["\']?([^"\'\s>]*chap9_\d+\.pdf[^"\'\s>]*)["\']?', section)
    if m:
        pdf_url = m.group(1)
    else:
        # pattern 2: dl-NNNNN-XXXXXXX-1.pdf 格式 (健保署 download URL)
        m = re.search(r'href=["\']?([^"\'\s>]*dl-\d+-[a-f0-9]+-\d+\.pdf[^"\'\s>]*)["\']?', section)
        if m:
            pdf_url = m.group(1)
        else:
            # pattern 3: 任何 .pdf
            m = re.search(r'href=["\']?([^"\'\s>]+\.pdf[^"\'\s>]*)["\']?', section)
            if m:
                pdf_url = m.group(1)
            else:
                return None
    
    # 把相對 URL 轉成絕對 URL
    if pdf_url.startswith('/'):
        pdf_url = "https://www.nhi.gov.tw" + pdf_url
    elif not pdf_url.startswith('http'):
        # 相對路徑，依 page_url 解析
        pdf_url = urllib.parse.urljoin(page_url, pdf_url)
    
    # 把 HTML entity 還原 (&amp; → &)
    pdf_url = pdf_url.replace('&amp;', '&')
    
    return pdf_url

def extract_pdf_url_from_markdown(md, page_url):
    """從 r.jina.ai 取得的 markdown 中找 PDF 連結
    
    markdown 格式: [text](url)
    """
    idx = md.find("第九節")
    if idx < 0:
        return None
    end_idx = md.find("第十節", idx)
    if end_idx < 0:
        end_idx = idx + 3000
    section = md[idx:end_idx]
    
    # markdown 連結: [name](url)
    m = re.search(r'\[([^\]]*chap9_\d+[^\]]*\.pdf)\]\(([^)]+)\)', section)
    if m:
        return m.group(2)
    m = re.search(r'\[([^\]]*\.pdf)\]\(([^)]+\.pdf[^)]*)\)', section)
    if m:
        return m.group(2)
    # 純 URL 也試試
    m = re.search(r'(https?://[^\s)]+chap9_\d+\.pdf)', section)
    if m:
        return m.group(1)
    return None

def normalize_date(d):
    if not d: return None
    parts = re.split(r'[./]', d)
    if len(parts) == 3:
        return f"{int(parts[0])}.{int(parts[1])}.{int(parts[2])}"
    return d

def date_key(d):
    """把民國日期轉成可比大小的 tuple；無法解析回 None"""
    n = normalize_date(d)
    if not n:
        return None
    parts = re.split(r'[./]', n)
    if len(parts) != 3:
        return None
    try:
        return tuple(int(x) for x in parts)
    except ValueError:
        return None

def is_stale(found, base):
    """網站日期比系統基準舊 -> 疑似過期快取，不採信

    （見 CLAUDE.md「過期快取不得當結論」該條坑）

    無法解析時回 False：寧可誤報一次「有更新」，
    也不要把讀不到的狀況誤判成「沒有更新」。
    """
    a, b = date_key(found), date_key(base)
    if a is None or b is None:
        return False
    return a < b

def fetch_app_data_date():
    """讀線上 App 畫面上的 data-date 當比對基準。

    這是刻意的：版本的單一真相留在 App 自己身上，所以不會出現
    「改版了卻忘記改偵測器裡的常數、於是每週收到假通知」。
    抓不到回 None，呼叫端退回 CURRENT_DATA_DATE。
    """
    try:
        html = fetch(APP_URL, STRATEGIES[0]['ua'])
    except Exception as e:
        print(f"  讀不到 App 頁面 ({type(e).__name__}: {e})")
        return None
    m = re.search(r'data-date="([\d.]+)"', html)
    if not m:
        print(f"  App 頁面讀到了（{len(html):,} bytes），但找不到 data-date 屬性")
        return None
    print(f"  App 資料日期: {m.group(1)}")
    return m.group(1)

def main():
    print(f"讀取比對基準: {APP_URL}")
    app_date = fetch_app_data_date()
    if app_date:
        base_date = app_date
        base_src = "App 線上頁面的 data-date"
        if normalize_date(app_date) != normalize_date(CURRENT_DATA_DATE):
            print(f"  註：CURRENT_DATA_DATE 常數是 {normalize_date(CURRENT_DATA_DATE)}，"
                  f"與 App 實際的 {normalize_date(app_date)} 不一致 -> 以 App 為準")
    else:
        base_date = CURRENT_DATA_DATE
        base_src = "CURRENT_DATA_DATE 常數（讀不到 App，退回）"

    print(f"系統當前資料版本: {normalize_date(base_date)}（來源: {base_src}）")
    print(f"目標頁面: {TARGET_URL}\n")
    
    new_date = None
    pdf_url = None
    last_error = None
    success_strategy = None
    success_html = None
    stale_hits = []
    
    for i, s in enumerate(STRATEGIES):
        print(f"嘗試 #{i+1}: {s['name']}")
        print(f"  URL: {s['url'][:80]}{'...' if len(s['url']) > 80 else ''}")
        try:
            html = fetch(s['url'], s['ua'])
            print(f"  HTTP 200, 內容 {len(html):,} bytes")
            found = extract_chap9_date(html)
            if found and is_stale(found, base_date):
                # 比基準舊 = 不可能是新版，必定是過期快取/鏡像。
                # 不採信、也不當成「沒有更新」，直接換下一個策略。
                stale_hits.append((s['name'], normalize_date(found)))
                print(f"  ⚠ 疑似過期快取: {normalize_date(found)} 比系統基準 "
                      f"{normalize_date(base_date)} 舊，不採信，改試下一個策略")
            elif found:
                new_date = found
                success_strategy = s['name']
                success_html = html
                
                # 同時嘗試找 PDF URL
                if "r.jina.ai" in s['name']:
                    pdf_url = extract_pdf_url_from_markdown(html, TARGET_URL)
                else:
                    pdf_url = extract_pdf_url(html, TARGET_URL)
                if pdf_url:
                    print(f"    PDF URL: {pdf_url}")
                else:
                    print(f"    (未找到 PDF 下載連結)")
                break
            else:
                print(f"  解析失敗")
        except urllib.error.HTTPError as e:
            print(f"  HTTP {e.code}: {e.reason}")
            last_error = f"{s['name']}: HTTP {e.code}"
        except Exception as e:
            print(f"  錯誤: {type(e).__name__}: {e}")
            last_error = f"{s['name']}: {e}"
        
        if i < len(STRATEGIES) - 1:
            time.sleep(2)
        print()
    
    if not new_date:
        base = normalize_date(base_date)
        if stale_hits:
            detail = ", ".join(f"{n}={d}" for n, d in stale_hits)
            print(f"\n❌ 本週查不到：沒有任何來源給出可信日期（不早於基準 {base}）")
            print(f"   疑似過期快取: {detail}")
            if last_error:
                print(f"   其餘來源錯誤: {last_error}")
            print(f"   「查不到」不等於「沒有更新」，請手動確認: {TARGET_URL}")
            err = f"查不到可信日期（基準 {base}）。疑似過期快取: {detail}"
            if last_error:
                err += f"；其餘來源錯誤: {last_error}"
        else:
            print(f"\n❌ 所有策略都失敗")
            print(f"最後錯誤: {last_error}")
            err = last_error or 'unknown'
        output_file = os.environ.get("GITHUB_OUTPUT")
        if output_file:
            with open(output_file, "a") as f:
                f.write(f"updated=false\n")
                f.write(f"check_failed=true\n")
                f.write(f"error={err}\n")
        sys.exit(1)
    
    new_n = normalize_date(new_date)
    cur_n = normalize_date(base_date)
    
    print(f"\n比對結果 (來源: {success_strategy}):")
    print(f"  系統版本: {cur_n}")
    print(f"  網站版本: {new_n}")
    
    nk, ck = date_key(new_n), date_key(cur_n)
    is_updated = (nk > ck) if (nk and ck) else (new_n != cur_n)
    
    # === 如果有更新，下載 PDF ===
    pdf_downloaded = False
    pdf_path = None
    if is_updated and pdf_url:
        print(f"\n下載 PDF: {pdf_url}")
        try:
            # 先用相同 UA 嘗試
            pdf_bytes = fetch(pdf_url, STRATEGIES[0]['ua'], timeout=60, return_bytes=True)
            print(f"  PDF 大小: {len(pdf_bytes):,} bytes")
            # 存到 artifact 路徑
            os.makedirs("nhi_artifacts", exist_ok=True)
            pdf_filename = f"chap9_{new_n.replace('.', '_')}.pdf"
            pdf_path = f"nhi_artifacts/{pdf_filename}"
            with open(pdf_path, "wb") as f:
                f.write(pdf_bytes)
            pdf_downloaded = True
            print(f"  ✅ 已存到 {pdf_path}")
        except Exception as e:
            print(f"  ❌ PDF 下載失敗: {e}")
            # 嘗試 r.jina.ai 代理 PDF (它也可以代理檔案)
            try:
                proxy_url = f"https://r.jina.ai/{pdf_url}"
                print(f"  改用代理: {proxy_url}")
                # 但 r.jina.ai 會把 PDF 轉 markdown，沒用
                # 直接放棄，讓人工下載
            except:
                pass
    
    output_file = os.environ.get("GITHUB_OUTPUT")
    if output_file:
        with open(output_file, "a") as f:
            f.write(f"updated={'true' if is_updated else 'false'}\n")
            f.write(f"new_date={new_n}\n")
            f.write(f"old_date={cur_n}\n")
            f.write(f"check_failed=false\n")
            f.write(f"source={success_strategy}\n")
            f.write(f"pdf_url={pdf_url or ''}\n")
            f.write(f"pdf_downloaded={'true' if pdf_downloaded else 'false'}\n")
            if pdf_path:
                f.write(f"pdf_path={pdf_path}\n")
    
    if is_updated:
        print(f"\n✅ 偵測到更新! {cur_n} → {new_n}")
        if pdf_downloaded:
            print(f"   PDF 已下載: {pdf_path}")
        else:
            print(f"   PDF 自動下載失敗,需手動到健保署網站下載")
    else:
        print(f"\n✓ 沒有更新 (皆為 {cur_n})")

if __name__ == "__main__":
    main()
