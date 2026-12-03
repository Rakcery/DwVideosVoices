# DWvideos - Instagram indirici (girişsiz, herkese açık gönderiler)
#
# Neden ayrı: yt-dlp girişsiz Instagram için "tarayıcı taklidi" (curl_cffi) istiyor,
# o kütüphane Android'de yok. Biz aynı istekleri düz urllib ile atıyoruz.
#
# Sırayla şu yollar denenir, biri video linki bulursa durur:
#   1) Link önizleme botu taklidi (WhatsApp/Facebook) -> sayfadaki og:video etiketi
#   2) Yeni GraphQL API'si (yt-dlp'nin kullandığı)     -> media_id ile
#   3) Gömme (embed) sayfası                             -> HTML içindeki herhangi bir .mp4
#   4) Eski GraphQL sorgusu                              -> shortcode ile (çoğu zaman giriş istiyor)

import html as _html
import http.cookiejar
import json
import re
import urllib.parse
import urllib.request

APP_ID = "936619743392459"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
_CODE_RE = re.compile(r"instagram\.com/(?:[^/?#]+/)?(?:p|reels?|tv)/([A-Za-z0-9_-]+)")


class InstagramError(Exception):
    pass


def is_instagram(url):
    return "instagram.com" in (url or "").lower()


def shortcode_from_url(url):
    m = _CODE_RE.search(url or "")
    return m.group(1) if m else None


def shortcode_to_pk(code):
    """Gönderi kodunu (DfGy6H...) sayısal ID'ye çevirir. Kod aslında base64 benzeri bir sayı."""
    if len(code) > 28:  # gizli gönderilerde sona 28 karakter ekleniyor
        code = code[:-28]
    n = 0
    for c in code:
        n = n * 64 + _CHARS.index(c)
    return n


class _Session:
    """Çerezleri (csrftoken vb.) hatırlayan basit tarayıcı."""

    def __init__(self, ssl_ctx):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar),
            urllib.request.HTTPSHandler(context=ssl_ctx))

    def cookie(self, name):
        for c in self.jar:
            if c.name == name:
                return c.value
        return None

    def get(self, url, headers=None):
        h = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}
        h.update(headers or {})
        with self.opener.open(urllib.request.Request(url, headers=h), timeout=20) as r:
            return r.read().decode("utf-8", "replace"), r.geturl()

    def post(self, url, data, headers=None):
        h = {"User-Agent": UA, "Content-Type": "application/x-www-form-urlencoded"}
        h.update(headers or {})
        body = urllib.parse.urlencode(data).encode()
        with self.opener.open(urllib.request.Request(url, data=body, headers=h), timeout=20) as r:
            return parse_json(r.read().decode("utf-8", "replace"))


def parse_json(text):
    """Facebook/Instagram bazen JSON'un başına 'for (;;);' koyuyor (güvenlik için). Onu atıp çözer.
    Çözemezse cevabın başını hataya yazar ki ne döndüğünü görelim."""
    t = (text or "").strip()
    if t.startswith("for (;;);"):
        t = t[len("for (;;);"):]
    try:
        return json.loads(t)
    except ValueError:
        head = re.sub(r"\s+", " ", t[:70]) or "boş cevap"
        raise ValueError(f"JSON değil: {head}")


def _best_video(media, audio_only=False):
    """API cevabındaki gönderiden en büyük videoyu seçer. Dönüş: (url, başlık) ya da None."""
    if not isinstance(media, dict):
        return None
    caption = ""
    cap = media.get("caption")
    if isinstance(cap, dict):
        caption = cap.get("text") or ""
    elif isinstance(media.get("edge_media_to_caption"), dict):
        edges = media["edge_media_to_caption"].get("edges") or []
        if edges:
            caption = (edges[0].get("node") or {}).get("text") or ""
    title = caption.split("\n")[0][:80] if caption else ""

    # Yeni API: video_versions listesi (ses + görüntü tek mp4)
    versions = media.get("video_versions") or []
    if versions:
        best = max(versions, key=lambda v: (v.get("width") or 0) * (v.get("height") or 0))
        return best.get("url"), title
    # Eski API: tek video_url
    if media.get("video_url"):
        return media["video_url"], title
    # Kaydırmalı (carousel) gönderi: ilk videoyu al
    for item in media.get("carousel_media") or []:
        r = _best_video(item)
        if r and r[0]:
            return r[0], title
    for edge in (media.get("edge_sidecar_to_children") or {}).get("edges") or []:
        r = _best_video(edge.get("node"))
        if r and r[0]:
            return r[0], title
    return None


_BOT_UAS = (
    "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
    "WhatsApp/2.24.25.78 A",
)


def _meta(html, prop):
    for pat in (rf'<meta[^>]+property="{prop}"[^>]+content="([^"]+)"',
                rf'<meta[^>]+content="([^"]+)"[^>]+property="{prop}"'):
        m = re.search(pat, html)
        if m:
            return _html.unescape(m.group(1))
    return None


def _try_og(s, code):
    """Instagram, WhatsApp/Facebook link önizlemesi için videonun direkt adresini og:video'da veriyor."""
    last = "video yok"
    for ua in _BOT_UAS:
        for path in ("reel", "p"):
            try:
                html, _ = s.get(f"https://www.instagram.com/{path}/{code}/", headers={"User-Agent": ua})
            except Exception as e:
                last = str(e)[:50]
                continue
            v = _meta(html, "og:video:secure_url") or _meta(html, "og:video")
            if v:
                title = _meta(html, "og:title") or ""
                # "Kullanıcı on Instagram: "açıklama"" -> sadece açıklama kısmı
                m = re.search(r'Instagram:\s*["\u201c](.+?)["\u201d]?$', title)
                return v, (m.group(1) if m else "")
            if _meta(html, "og:image"):
                last = "önizleme var, video yok"
    raise ValueError(last)


# https: ile başlayıp .mp4 içeren adres; kaçışlı "\/" eğik çizgileri de kabul eder
_MP4_RE = re.compile(r"https?:[^\"'\s<>]+?\.mp4[^\"'\s<>]*")


def _find_mp4(html):
    """Sayfadaki (kaçışlı ya da düz) ilk .mp4 adresini bulur."""
    for m in _MP4_RE.finditer(html):
        u = m.group(0)
        u = u.replace("\\\\/", "/").replace("\\/", "/")
        u = u.replace("\\\\u0026", "&").replace("\\u0026", "&").replace("&amp;", "&")
        u = u.rstrip("\\")
        if "cdninstagram" in u or "fbcdn" in u:
            return u
    return None


def _try_new_graphql(s, code, lsd):
    pk = shortcode_to_pk(code)
    data = s.post("https://www.instagram.com/api/graphql", {
        "lsd": lsd or "",
        "fb_api_caller_class": "RelayModern",
        "fb_api_req_friendly_name": "PolarisLoggedOutDesktopWWWPostRootContentQuery",
        "server_timestamps": "true",
        "variables": json.dumps({"media_id": str(pk)}, separators=(",", ":")),
        "doc_id": "27130156389949648",
    }, headers={
        "X-IG-App-ID": APP_ID,
        "X-FB-LSD": lsd or "",
        "X-CSRFToken": s.cookie("csrftoken") or "",
        "X-FB-Friendly-Name": "PolarisLoggedOutDesktopWWWPostRootContentQuery",
        "X-ASBD-ID": "359341",
        "X-Requested-With": "XMLHttpRequest",
        "Origin": "https://www.instagram.com",
        "Referer": f"https://www.instagram.com/p/{code}/",
    })
    media = (((data or {}).get("data") or {}).get("xig_polaris_media") or {}).get("if_not_gated_logged_out")
    return _best_video(media)


def _try_old_graphql(s, code, lsd):
    data = s.post("https://www.instagram.com/graphql/query", {
        "variables": json.dumps({"shortcode": code}, separators=(",", ":")),
        "doc_id": "8845758582119845",
        "lsd": lsd or "",
    }, headers={
        "X-IG-App-ID": APP_ID,
        "X-FB-LSD": lsd or "",
        "X-CSRFToken": s.cookie("csrftoken") or "",
        "Origin": "https://www.instagram.com",
        "Referer": f"https://www.instagram.com/p/{code}/",
    })
    d = (data or {}).get("data") or {}
    media = d.get("xdt_shortcode_media") or d.get("shortcode_media")
    return _best_video(media)


def _try_embed(s, code):
    html, _ = s.get(f"https://www.instagram.com/p/{code}/embed/captioned/")
    # Embed sayfasında JSON, JS içinde kaçışlı (\") metin olarak duruyor
    for pat in (r'"video_url"\s*:\s*"([^"]+)"', r'\\"video_url\\"\s*:\s*\\"(.+?)\\"'):
        m = re.search(pat, html)
        if m:
            raw = m.group(1).replace('\\\\/', '/').replace('\\/', '/')
            try:
                raw = json.loads(f'"{raw}"')  # & gibi kaçışları çöz
            except ValueError:
                raw = raw.replace("\\u0026", "&")
            return raw, ""
    m = re.search(r'<video[^>]+src="([^"]+)"', html)
    if m:
        return m.group(1).replace("&amp;", "&"), ""
    u = _find_mp4(html)
    if u:
        return u, ""
    if "login" in html.lower()[:5000] and "embed" not in html.lower()[:2000]:
        raise ValueError("giriş sayfasına yönlendirdi")
    return None


def find_video(url, ssl_ctx):
    """Instagram linkinden indirilebilir mp4 adresini bulur. Dönüş: (video_url, başlık, kod)."""
    code = shortcode_from_url(url)
    if not code:
        raise InstagramError("Bu Instagram linkinde gönderi kodu yok. Reels/gönderi linki paylaş.")

    s = _Session(ssl_ctx)
    lsd = None
    errors = []
    try:
        # Ana sayfa: csrftoken çerezini ve LSD anahtarını almak için
        html, final = s.get("https://www.instagram.com/")
        m = (re.search(r'\["LSD",\[\],\{"token":"([^"]+)"', html)
             or re.search(r'"lsd"\s*:\s*"([^"]+)"', html)
             or re.search(r'id="__eqmc"[^>]*>[^<]*"l"\s*:\s*"([^"]+)"', html))
        lsd = m.group(1) if m else None
    except Exception as e:
        errors.append(f"oturum: {e}")

    if not lsd:
        errors.append("lsd yok")
    for name, fn in (("og", lambda: _try_og(s, code)),
                     ("api", lambda: _try_new_graphql(s, code, lsd)),
                     ("embed", lambda: _try_embed(s, code)),
                     ("graphql", lambda: _try_old_graphql(s, code, lsd))):
        try:
            r = fn()
            if r and r[0]:
                return r[0], r[1], code
            errors.append(f"{name}: video yok")
        except Exception as e:
            errors.append(f"{name}: {str(e)[:90]}")

    raise InstagramError("Instagram videoyu vermedi (gizli hesap, giriş gerekli ya da "
                         "Instagram engelledi). Ayrıntı: " + " | ".join(errors))
