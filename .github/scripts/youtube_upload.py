"""Bir reels'i YouTube Shorts olarak yukler, kapagini ekler.

Sonucu tek satir halinde "::notice title=SONUC::{json}" olarak yazar; Claude'un
gorevi bunu check-run annotation'larindan okur. Ayni baslikli video kanalin son
50 yuklemesinde varsa tekrar yuklemez (cift yuklemeye karsi).
"""
import json
import os
import sys
import tempfile
import urllib.request

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

SCOPES = ["https://www.googleapis.com/auth/youtube"]


def sonuc(**kw):
    kw.setdefault("klasor", os.environ.get("IN_KLASOR", ""))
    line = json.dumps(kw, ensure_ascii=False)
    print(f"::notice title=SONUC::{line}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(f"```json\n{line}\n```\n")


def indir(url, path):
    if not url.startswith("https://"):
        raise ValueError(f"https olmayan adres: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "reels-uploader"})
    with urllib.request.urlopen(req, timeout=120) as r, open(path, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    return os.path.getsize(path)


def main():
    env = os.environ
    for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"):
        if not env.get(k):
            sonuc(durum="hata", hata=f"{k} gizli anahtari tanimli degil")
            return 1

    title = env["IN_TITLE"].strip()[:100]
    description = env["IN_DESCRIPTION"].replace("\\n", "\n")[:5000]
    tags = [t.strip().lstrip("#") for t in env.get("IN_TAGS", "").split(",") if t.strip()]
    privacy = env.get("IN_PRIVACY") or "public"

    creds = Credentials(
        None,
        refresh_token=env["YT_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=env["YT_CLIENT_ID"],
        client_secret=env["YT_CLIENT_SECRET"],
        scopes=SCOPES,
    )
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)

    # Cift yukleme kontrolu: kanalin son 50 yuklemesinde ayni baslik var mi?
    ch = yt.channels().list(part="contentDetails,snippet", mine=True).execute()
    if not ch.get("items"):
        sonuc(durum="hata", hata="Yetkili hesapta YouTube kanali bulunamadi")
        return 1
    kanal = ch["items"][0]["snippet"]["title"]
    uploads = ch["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    items = yt.playlistItems().list(part="snippet", playlistId=uploads, maxResults=50).execute()
    for it in items.get("items", []):
        if it["snippet"]["title"].strip() == title:
            vid = it["snippet"]["resourceId"]["videoId"]
            sonuc(durum="zaten_var", video_id=vid, url=f"https://www.youtube.com/shorts/{vid}", kanal=kanal)
            return 0

    tmp = tempfile.mkdtemp()
    vpath = os.path.join(tmp, "video.mp4")
    size = indir(env["IN_VIDEO_URL"], vpath)
    print(f"Video indirildi: {size} bayt, kanal: {kanal}")

    body = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags,
            "categoryId": "22",
            "defaultLanguage": "tr",
            "defaultAudioLanguage": "tr",
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": True,
        },
    }
    media = MediaFileUpload(vpath, mimetype="video/mp4", chunksize=8 << 20, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media, notifySubscribers=True)
    resp = None
    while resp is None:
        status, resp = req.next_chunk()
        if status:
            print(f"Yukleniyor: %{int(status.progress() * 100)}")
    vid = resp["id"]
    out = {"durum": "paylasildi", "video_id": vid, "url": f"https://www.youtube.com/shorts/{vid}",
           "kanal": kanal, "gizlilik": resp.get("status", {}).get("privacyStatus"),
           "sentetik": resp.get("status", {}).get("containsSyntheticMedia")}

    cover = env.get("IN_COVER_URL", "").strip()
    if cover:
        try:
            cpath = os.path.join(tmp, "kapak.jpg")
            indir(cover, cpath)
            yt.thumbnails().set(videoId=vid, media_body=MediaFileUpload(cpath, mimetype="image/jpeg")).execute()
            out["kapak"] = True
        except (HttpError, OSError, ValueError) as e:
            out["kapak"] = False
            out["kapak_hata"] = str(e)[:300]
    sonuc(**out)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except HttpError as e:
        sonuc(durum="hata", hata=f"HTTP {e.resp.status}: {str(e)[:400]}")
        sys.exit(1)
    except Exception as e:  # noqa: BLE001
        sonuc(durum="hata", hata=f"{type(e).__name__}: {str(e)[:400]}")
        sys.exit(1)
