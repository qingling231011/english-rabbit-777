#!/usr/bin/env python3
"""Build the offline voice pack (stored ZIP + manifest.json).

Inventory: tools/voice-pack-inventory.json with {"texts": [...], "words": [...]}.
Words must come from the primary human-voice source; phrases/extensions fall
back to the secondary source only when the primary fetch fails.
Output: english-rabbit-777-voice-pack-v1.zip + voice-pack-meta.json
"""
import concurrent.futures
import subprocess
import tempfile
import hashlib
import json
import pathlib
import time
import urllib.parse
import urllib.request
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
CACHE = ROOT / ".voice-pack-cache"
OUT_ZIP = ROOT / "english-rabbit-777-voice-pack-v1.zip"
OUT_META = ROOT / "voice-pack-meta.json"
PACK_VERSION = "1.0"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


def primary_url(text, accent):
    t = 1 if accent == "UK" else 2
    return "https://dict.youdao.com/dictvoice?audio=" + urllib.parse.quote(text) + f"&type={t}"


def fallback_url(text):
    return ("https://fanyi.baidu.com/gettts?lan=en&text="
            + urllib.parse.quote(text) + "&spd=3&source=web")


def fetch(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        data = r.read()
        ctype = r.headers.get_content_type()
    if len(data) < 500:
        raise ValueError(f"bad audio ctype={ctype} size={len(data)} head={data[:8]!r}")
    if data[:4] == b"RIFF":
        # Primary source sometimes returns WAV human voice labelled mpeg;
        # transcode to mp3 so the pack stays uniform audio/mpeg.
        with tempfile.NamedTemporaryFile(suffix=".wav") as f:
            f.write(data); f.flush()
            out = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", f.name, "-codec:a", "libmp3lame",
                 "-b:a", "64k", "-ar", "44100", "-ac", "1", "-f", "mp3", "-"],
                capture_output=True, check=True)
        if len(out.stdout) < 500:
            raise ValueError("wav transcode produced tiny mp3")
        return out.stdout
    if ctype != "audio/mpeg" or data[:3] not in (b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        raise ValueError(f"bad audio ctype={ctype} size={len(data)} head={data[:8]!r}")
    return data


def fetch_with_retries(url, tries=3):
    last = None
    for i in range(tries):
        try:
            return fetch(url)
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.5 * (i + 1))
    raise last


def get_entry(job):
    idx, text, accent, is_word = job
    # Cache keyed by text+accent hash, not inventory index: appending new
    # texts later must never reuse a cached file for a different text.
    key = hashlib.sha256(f"{accent}|{text}".encode("utf-8")).hexdigest()[:24]
    cache_file = CACHE / f"{key}.mp3"
    src_file = CACHE / f"{key}.src"
    if cache_file.exists() and cache_file.stat().st_size >= 500 and src_file.exists():
        return idx, text, accent, is_word, src_file.read_text().strip(), None
    try:
        data = fetch_with_retries(primary_url(text, accent))
        source = "primary"
    except Exception as e1:  # noqa: BLE001
        if is_word:
            return idx, text, accent, is_word, None, f"primary failed: {e1}"
        try:
            data = fetch_with_retries(fallback_url(text))
            source = "fallback"
        except Exception as e2:  # noqa: BLE001
            return idx, text, accent, is_word, None, f"primary: {e1}; fallback: {e2}"
    cache_file.write_bytes(data)
    src_file.write_text(source)
    return idx, text, accent, is_word, source, None


def main():
    inv = json.loads((ROOT / "tools" / "voice-pack-inventory.json").read_text(encoding="utf-8"))
    texts = inv["texts"]
    words = set(inv["words"])
    CACHE.mkdir(exist_ok=True)
    jobs = []
    for i, text in enumerate(texts):
        for accent in ("US", "UK"):
            jobs.append((i, text, accent, text in words))
    results = {}
    failures = []
    stats = {"word_primary": 0, "phrase_primary": 0, "fallback": 0, "failed": 0}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        for idx, text, accent, is_word, source, err in ex.map(get_entry, jobs):
            if err:
                failures.append({"text": text, "accent": accent, "error": err})
                stats["failed"] += 1
                continue
            results[(idx, accent)] = source
            if source == "fallback":
                stats["fallback"] += 1
            elif is_word:
                stats["word_primary"] += 1
            else:
                stats["phrase_primary"] += 1
    entries = []
    with zipfile.ZipFile(OUT_ZIP, "w", compression=zipfile.ZIP_STORED) as z:
        for i, text in enumerate(texts):
            for accent in ("US", "UK"):
                if (i, accent) not in results:
                    continue
                name = f"audio/{i:05d}-{accent.lower()}.mp3"
                info = zipfile.ZipInfo(name, date_time=(2026, 12, 17, 0, 0, 0))
                info.compress_type = zipfile.ZIP_STORED
                info.external_attr = 0o644 << 16
                key = hashlib.sha256(f"{accent}|{text}".encode("utf-8")).hexdigest()[:24]
                z.writestr(info, (CACHE / f"{key}.mp3").read_bytes())
                entries.append({"text": text, "accent": accent, "file": name})
        manifest = {
            "format": "rabbit777-voice-pack",
            "packVersion": PACK_VERSION,
            "counts": {"texts": len(texts), "entries": len(entries)},
            "entries": entries,
        }
        info = zipfile.ZipInfo("manifest.json", date_time=(2026, 12, 17, 0, 0, 0))
        info.compress_type = zipfile.ZIP_STORED
        info.external_attr = 0o644 << 16
        z.writestr(info, json.dumps(manifest, ensure_ascii=False))
    data = OUT_ZIP.read_bytes()
    meta = {
        "version": PACK_VERSION,
        "url": "https://github.com/qingling231011/english-rabbit-777/releases/download/voice-pack-v1/english-rabbit-777-voice-pack-v1.zip",
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "texts": len(texts),
        "entries": len(entries),
        "stats": stats,
        "failures": failures,
    }
    OUT_META.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: meta[k] for k in ("size", "sha256", "texts", "entries", "stats")}, ensure_ascii=False))
    if failures:
        print("FAILURES", len(failures))
        for f in failures[:50]:
            print(f)
    # Word entries must never fail silently in CI.
    word_failures = [f for f in failures if f["text"] in words]
    if word_failures:
        raise SystemExit(f"word audio failures: {len(word_failures)}")


if __name__ == "__main__":
    main()
