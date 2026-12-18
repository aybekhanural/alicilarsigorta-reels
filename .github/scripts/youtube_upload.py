"""youtube/kuyruk.json'daki sirasi gelmis ilk reels'i YouTube Shorts olarak yukler.

kuyruk.json: [{"klasor", "video_url", "cover_url", "title", "description",
               "tags": [..], "zaman": "2026-12-18T12:15:00+03:00", "privacy": "public"}]
sonuc.json:  {"<klasor>": {"durum": "paylasildi"|"hata"|"zaten_var", "video_id", "url",
               "kapak", "zaman", "hata", "deneme"}}
Hata alan oge 3 denemeye kadar sonraki calismalarda tekrar denenir; video
yuklendiyse (video_id varsa) asla tekrar yuklenmez.
"""
import datetime as dt
import json
import os
import sys
import tempfile
import time
import urllib.parse
import urllib.request

KUYRUK = "youtube/kuyruk.json"
SONUC = "youtube/sonuc.json"
KAPAK_YENILE = "youtube/kapak_yenile.json"
MAX_DENEME = 3
GUNLUK_SINIR = 6


def gh_get(path, raw=False):
    repo = os.environ.get("GITHUB_REPOSITORY", "aybekhanural/alicilarsigorta-reels")
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/{path}",
        headers={"Authorization": f"Bearer {os.environ.get('GH_TOKEN', '')}",
                 "Accept": "application/vnd.github.raw" if raw else "application/vnd.github+json",
                 "User-Agent": "reels-uploader"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def tum_kuyruklar():
    """main'in ve claude/* dallarinin youtube/kuyruk.json'larini birlestirir (klasor basina ilk kayit)."""
    ogeler = list(oku(KUYRUK, []))
    dallar = []
    for sayfa in range(1, 6):
        try:
            b = json.loads(gh_get(f"branches?per_page=100&page={sayfa}"))
        except Exception as e:  # noqa: BLE001
            print(f"Dal listesi okunamadi: {e}")
            break
        dallar += [x["name"] for x in b]
        if len(b) < 100:
            break
    for d in dallar:
        if not d.startswith("claude/"):
            continue
        try:
            ek = json.loads(gh_get(f"contents/{KUYRUK}?ref={urllib.parse.quote(d, safe='')}", raw=True))
            if isinstance(ek, list):
                ogeler += ek
        except Exception:  # noqa: BLE001
            pass
    # Ayni klasor birden fazla yerde siradaysa en erken zamanli kayit gecerli.
    secili = {}
    for it in ogeler:
        k = it.get("klasor")
        if not k:
            continue
        if k not in secili or (it.get("zaman") or "") < (secili[k].get("zaman") or ""):
            secili[k] = it
    return sorted(secili.values(), key=lambda it: it.get("zaman") or "")


def now():
    return dt.datetime.now(dt.timezone.utc)


def oku(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def indir(url, path):
    if not url.startswith("https://"):
        raise ValueError(f"https olmayan adres: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "reels-uploader"})
    with urllib.request.urlopen(req, timeout=120) as r, open(path, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    return os.path.getsize(path)


def sec(kuyruk, sonuc):
    for it in kuyruk:
        k = it.get("klasor")
        if not k:
            continue
        s = sonuc.get(k, {})
        if s.get("video_id") or s.get("durum") in ("paylasildi", "zaten_var"):
            continue
        if s.get("deneme", 0) >= MAX_DENEME:
            continue
        z = it.get("zaman")
        if z and dt.datetime.fromisoformat(z) > now():
            continue
        return it
    return None


def yt_istemci():
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    env = os.environ
    creds = Credentials(
        None,
        refresh_token=env["YT_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=env["YT_CLIENT_ID"],
        client_secret=env["YT_CLIENT_SECRET"],
    )
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def islenme_durumu(yt, vid):
    r = yt.videos().list(part="processingDetails,status", id=vid).execute()
    if not r.get("items"):
        return "yok"
    v = r["items"][0]
    return (v.get("processingDetails") or {}).get("processingStatus") or v.get("status", {}).get("uploadStatus", "")


def kapak_uygula(yt, vid, cover, bekle_sn=0):
    """Shorts icin kapak ancak video islendikten sonra uygulanir (Google thumbnails.set notu).
    Donus: True (uygulandi), "bekliyor" (video hala isleniyor) veya hata metni."""
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    bitis = time.time() + bekle_sn
    while True:
        durum = islenme_durumu(yt, vid)
        if durum in ("succeeded", "processed"):
            break
        if durum in ("failed", "terminated", "rejected", "yok"):
            return f"video durumu: {durum}"
        if time.time() >= bitis:
            return "bekliyor"
        time.sleep(20)
    try:
        cpath = os.path.join(tempfile.mkdtemp(), "kapak.jpg")
        indir(cover, cpath)
        yt.thumbnails().set(videoId=vid, media_body=MediaFileUpload(cpath, mimetype="image/jpeg")).execute()
        return True
    except (HttpError, OSError, ValueError) as e:
        return str(e)[:300]


def kapak_ver(out, sonucu):
    if sonucu is True:
        out.update(kapak=True, kapak_islendi_sonra=True)
        out.pop("kapak_hata", None)
    else:
        out["kapak"] = False
        out["kapak_hata"] = sonucu


def yukle(it):
    from googleapiclient.http import MediaFileUpload

    yt = yt_istemci()
    title = it["title"].strip()[:100]

    ch = yt.channels().list(part="contentDetails,snippet", mine=True).execute()
    if not ch.get("items"):
        return {"durum": "hata", "hata": "Yetkili hesapta YouTube kanali yok"}
    kanal = ch["items"][0]["snippet"]["title"]
    uploads = ch["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    items = yt.playlistItems().list(part="snippet", playlistId=uploads, maxResults=50).execute()
    for p in items.get("items", []):
        if p["snippet"]["title"].strip() == title:
            vid = p["snippet"]["resourceId"]["videoId"]
            return {"durum": "zaten_var", "video_id": vid, "url": f"https://www.youtube.com/shorts/{vid}", "kanal": kanal}

    tmp = tempfile.mkdtemp()
    vpath = os.path.join(tmp, "video.mp4")
    print(f"Video indirildi: {indir(it['video_url'], vpath)} bayt, kanal: {kanal}")
    body = {
        "snippet": {
            "title": title,
            "description": it.get("description", "")[:5000],
            "tags": [t.strip().lstrip("#") for t in it.get("tags", []) if t.strip()],
            "categoryId": "22",
            "defaultLanguage": "tr",
            "defaultAudioLanguage": "tr",
        },
        "status": {
            "privacyStatus": it.get("privacy", "public"),
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": True,
        },
    }
    media = MediaFileUpload(vpath, mimetype="video/mp4", chunksize=8 << 20, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media, notifySubscribers=True)
    resp = None
    while resp is None:
        st, resp = req.next_chunk()
        if st:
            print(f"Yukleniyor: %{int(st.progress() * 100)}")
    vid = resp["id"]
    out = {"durum": "paylasildi", "video_id": vid, "url": f"https://www.youtube.com/shorts/{vid}",
           "kanal": kanal, "gizlilik": resp.get("status", {}).get("privacyStatus")}
    cover = (it.get("cover_url") or "").strip()
    if cover:
        out["cover_url"] = cover
        kapak_ver(out, kapak_uygula(yt, vid, cover, bekle_sn=600))
    return out


def yaz(sonuc, etiket):
    os.makedirs("youtube", exist_ok=True)
    with open(SONUC, "w", encoding="utf-8") as f:
        json.dump(sonuc, f, ensure_ascii=False, indent=2)
        f.write("\n")
    with open("youtube/.son_klasor", "w") as f:
        f.write(etiket)


def kapak_turu(sonuc, kuyruk):
    """Kapagi video islendikten sonra uygulanmamis yuklemeler icin kapagi (yeniden) uygular."""
    ek = oku(KAPAK_YENILE, {})
    for k, v in ek.items():
        if k not in sonuc:
            sonuc[k] = {"durum": "paylasildi", "video_id": v["video_id"],
                        "url": f"https://www.youtube.com/shorts/{v['video_id']}",
                        "cover_url": v["cover_url"], "kaynak": v.get("kaynak", "windsor")}
    kapaklar = {it["klasor"]: it.get("cover_url") for it in kuyruk if it.get("klasor")}
    kapaklar.update({k: v["cover_url"] for k, v in ek.items()})
    bekleyen = [(k, v) for k, v in sonuc.items()
                if v.get("video_id") and not v.get("kapak_islendi_sonra") and v.get("kapak_deneme", 0) < 5]
    if not bekleyen:
        return False
    yt = yt_istemci()
    for k, v in bekleyen[:8]:
        cover = v.get("cover_url") or kapaklar.get(k)
        if not cover:
            continue
        v["cover_url"] = cover
        v["kapak_deneme"] = v.get("kapak_deneme", 0) + 1
        r = kapak_uygula(yt, v["video_id"], cover)
        kapak_ver(v, r)
        print(f"Kapak {k}: {r}")
    return True


def main():
    kuyruk = tum_kuyruklar()
    sonuc = oku(SONUC, {})
    anahtar_var = all(os.environ.get(x) for x in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"))
    degisti = False
    if anahtar_var:
        try:
            degisti = kapak_turu(sonuc, kuyruk)
        except Exception as e:  # noqa: BLE001
            print(f"Kapak turu hatasi: {e}")
    if degisti:
        yaz(sonuc, "kapak")
    bugun = now().date().isoformat()
    bugun_yuklenen = sum(1 for v in sonuc.values() if v.get("video_id") and str(v.get("zaman", "")).startswith(bugun))
    if bugun_yuklenen >= GUNLUK_SINIR:
        print(f"Gunluk sinir ({GUNLUK_SINIR}) doldu.")
        return 0
    it = sec(kuyruk, sonuc)
    if not it:
        print("Sirasi gelmis video yok.")
        return 0
    k = it["klasor"]
    print(f"Secilen: {k}")
    onceki = sonuc.get(k, {})
    if not anahtar_var:
        out = {"durum": "hata", "hata": "YT_* gizli anahtarlari eksik"}
    else:
        try:
            out = yukle(it)
        except Exception as e:  # noqa: BLE001
            out = {"durum": "hata", "hata": f"{type(e).__name__}: {str(e)[:400]}"}
    out["zaman"] = now().isoformat(timespec="seconds")
    out["deneme"] = onceki.get("deneme", 0) + 1
    sonuc[k] = out
    yaz(sonuc, f"{k} {out['durum']}")
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["durum"] != "hata" else 1


if __name__ == "__main__":
    sys.exit(main())
