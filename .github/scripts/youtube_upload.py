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
import urllib.request

KUYRUK = "youtube/kuyruk.json"
SONUC = "youtube/sonuc.json"
MAX_DENEME = 3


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


def yukle(it):
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    env = os.environ
    creds = Credentials(
        None,
        refresh_token=env["YT_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=env["YT_CLIENT_ID"],
        client_secret=env["YT_CLIENT_SECRET"],
    )
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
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
        try:
            cpath = os.path.join(tmp, "kapak.jpg")
            indir(cover, cpath)
            yt.thumbnails().set(videoId=vid, media_body=MediaFileUpload(cpath, mimetype="image/jpeg")).execute()
            out["kapak"] = True
        except (HttpError, OSError, ValueError) as e:
            out["kapak"] = False
            out["kapak_hata"] = str(e)[:300]
    return out


def main():
    kuyruk = oku(KUYRUK, [])
    sonuc = oku(SONUC, {})
    it = sec(kuyruk, sonuc)
    if not it:
        print("Sirasi gelmis video yok.")
        return 0
    k = it["klasor"]
    print(f"Secilen: {k}")
    onceki = sonuc.get(k, {})
    if not all(os.environ.get(x) for x in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN")):
        out = {"durum": "hata", "hata": "YT_* gizli anahtarlari eksik"}
    else:
        try:
            out = yukle(it)
        except Exception as e:  # noqa: BLE001
            out = {"durum": "hata", "hata": f"{type(e).__name__}: {str(e)[:400]}"}
    out["zaman"] = now().isoformat(timespec="seconds")
    out["deneme"] = onceki.get("deneme", 0) + 1
    sonuc[k] = out
    os.makedirs("youtube", exist_ok=True)
    with open(SONUC, "w", encoding="utf-8") as f:
        json.dump(sonuc, f, ensure_ascii=False, indent=2)
        f.write("\n")
    with open("youtube/.son_klasor", "w") as f:
        f.write(f"{k} {out['durum']}")
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["durum"] != "hata" else 1


if __name__ == "__main__":
    sys.exit(main())
