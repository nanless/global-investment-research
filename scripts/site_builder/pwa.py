"""True PWA manifest, pure-stdlib brand PNG icon generator, and resilient Service Worker builder."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import struct
from typing import Any
import zlib

if __package__:
    from .config import PROFILE_LAB, PROFILE_READER, PWA_HASHED_ASSETS
else:
    from site_builder.config import PROFILE_LAB, PROFILE_READER, PWA_HASHED_ASSETS


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack("!I", len(data)) + chunk_type + data + struct.pack("!I", crc)


def generate_brand_icon_png(size: int) -> bytes:
    """Generate a valid opaque RGB brand PNG icon (compass motif matching FAVICON_SVG) using pure stdlib."""
    dim = int(size)
    if dim <= 0:
        raise ValueError(f"PNG icon size must be positive, got {size!r}")
    if dim % 4 == 0 and dim >= 256:
        scale = 4
    elif dim % 2 == 0 and dim >= 128:
        scale = 2
    else:
        scale = 1
    base = dim // scale
    inv_span = 1.0 / max(1.0, float(base - 1))
    coord_scale = 64.0 / float(base)
    bg0 = (0x14, 0x1A, 0x24)
    bg1 = (0x22, 0x2B, 0x3A)
    gold = (0xD4, 0xA2, 0x38)

    def _blend(base_rgb: tuple[int, int, int], fg_rgb: tuple[int, int, int], alpha: float) -> tuple[int, int, int]:
        a = max(0.0, min(1.0, alpha))
        inv = 1.0 - a
        return (
            int(round(base_rgb[0] * inv + fg_rgb[0] * a)),
            int(round(base_rgb[1] * inv + fg_rgb[1] * a)),
            int(round(base_rgb[2] * inv + fg_rgb[2] * a)),
        )

    rows: list[bytes] = []
    for by in range(base):
        sy = (by + 0.5) * coord_scale
        dy = sy - 32.0
        ady = abs(dy)
        row_buf = bytearray()
        for bx in range(base):
            sx = (bx + 0.5) * coord_scale
            dx = sx - 32.0
            adx = abs(dx)
            t = 0.5 * (bx * inv_span + by * inv_span)
            r = int(round(bg0[0] + (bg1[0] - bg0[0]) * t))
            g = int(round(bg0[1] + (bg1[1] - bg0[1]) * t))
            b = int(round(bg0[2] + (bg1[2] - bg0[2]) * t))
            rgb = (r, g, b)

            dist = (dx * dx + dy * dy) ** 0.5
            if abs(dist - 16.0) <= 0.65:
                rgb = _blend(rgb, gold, 0.45)
            if abs(dist - 21.0) <= 1.25:
                rgb = _blend(rgb, gold, 0.92)
            if adx <= 20.0 and (adx / 20.0 + ady / 4.5) <= 1.0:
                rgb = _blend(rgb, gold, 0.35)
            if ady <= 20.0 and (adx / 5.5 + ady / 20.0) <= 1.0:
                rgb = gold
            if dist <= 3.8:
                rgb = bg0

            px = bytes(rgb)
            if scale == 1:
                row_buf.extend(px)
            else:
                row_buf.extend(px * scale)
        scanline = b"\x00" + bytes(row_buf)
        for _ in range(scale):
            rows.append(scanline)

    raw_data = b"".join(rows)
    ihdr = struct.pack("!IIBBBBB", dim, dim, 8, 2, 0, 0, 0)
    idat = zlib.compress(raw_data, level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def _compute_pwa_asset_hash(out_dir: Path | None) -> str:
    """Compute a deterministic 8-hex-char SHA-256 fingerprint across built static assets."""
    digest = hashlib.sha256()
    if out_dir is not None:
        for rel in PWA_HASHED_ASSETS:
            path = out_dir / rel
            digest.update(rel.encode("utf-8"))
            digest.update(b"\x00")
            if path.is_file():
                digest.update(path.read_bytes())
            digest.update(b"\x00")
    else:
        digest.update(b"no-assets")
    return digest.hexdigest()[:8]


def render_manifest_json(
    *,
    total_pool: int,
    site_profile: str,
    edition_id: str,
    promo_summary: dict[str, Any],
) -> dict[str, Any]:
    """Build the Web App Manifest dictionary for the static portal."""
    return {
        "name": "全球投研 · 六大市场（A/港/美 · 债/金/非美）",
        "short_name": "全球投研",
        "description": (
            f"机构级全球跨市场投研门户：A股、港股、美股、中美债率、黄金与非美全球六大市场驾驶舱、"
            f"全市场 K 线终端、{total_pool}只龙头筛选器与每周 11 班早晚研报。"
        ),
        "start_url": "./",
        "scope": "./",
        "display": "standalone",
        "background_color": "#f6f3ec",
        "theme_color": "#141a24",
        "site_profile": site_profile,
        "edition_id": edition_id,
        "promotion_gate_status": promo_summary,
        "icons": [
            {
                "src": "assets/icon-192.png",
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any maskable",
            },
            {
                "src": "assets/icon-512.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any maskable",
            },
            {
                "src": "assets/favicon.svg",
                "sizes": "any",
                "type": "image/svg+xml",
                "purpose": "any",
            },
        ],
    }


def render_service_worker_js(
    *,
    edition_id: str,
    site_profile: str = PROFILE_READER,
    asset_hash: str = "",
) -> str:
    """Generate a resilient, zero-dependency PWA Service Worker versioned by edition_id + static asset hash."""
    safe_ed = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(edition_id or "latest")).strip("-") or "latest"
    safe_prof = PROFILE_READER if site_profile == PROFILE_READER else PROFILE_LAB
    clean_hash = re.sub(r"[^0-9a-fA-F]+", "", str(asset_hash or "")).lower()[:16] or "00000000"
    cache_ver = f"gir-pwa-{safe_ed}-{safe_prof}-{clean_hash}"
    return (
        "/* Global Investment Research Static Portal Service Worker (auto-generated) */\n"
        '"use strict";\n\n'
        f"const EDITION_ID = {json.dumps(safe_ed)};\n"
        f"const CACHE_VERSION = {json.dumps(cache_ver)};\n"
        "const CACHE_NAME = CACHE_VERSION;\n"
        'const STATIC_CACHE = CACHE_NAME + "-static";\n'
        'const PAGE_CACHE = CACHE_NAME + "-pages";\n'
        'const KLINE_CACHE = CACHE_NAME + "-klines";\n'
        f"const PRECACHE_STATIC = {json.dumps(['./' + name for name in PWA_HASHED_ASSETS])};\n"
        "const PRECACHE_PAGES = [\n"
        '  "./",\n'
        '  "./index.html",\n'
        '  "./guide.html",\n'
        '  "./manifest.json",\n'
        "];\n\n"
        'self.addEventListener("install", function (event) {\n'
        "  event.waitUntil(\n"
        "    Promise.allSettled([\n"
        "      caches.open(STATIC_CACHE).then(function (cache) {\n"
        "        return Promise.allSettled(PRECACHE_STATIC.map(function (u) { return cache.add(u); }));\n"
        "      }),\n"
        "      caches.open(PAGE_CACHE).then(function (cache) {\n"
        "        return Promise.allSettled(PRECACHE_PAGES.map(function (u) { return cache.add(u); }));\n"
        "      }),\n"
        "    ]).then(function () {\n"
        "      return self.skipWaiting();\n"
        "    })\n"
        "  );\n"
        "});\n\n"
        'self.addEventListener("activate", function (event) {\n'
        "  let replacedPrior = false;\n"
        "  event.waitUntil(\n"
        "    caches.keys().then(function (keys) {\n"
        "      return Promise.allSettled(\n"
        "        keys.map(function (key) {\n"
        '          if (key.indexOf("gir-pwa-") === 0 && key !== STATIC_CACHE && key !== PAGE_CACHE && key !== KLINE_CACHE) {\n'
        "            return caches.delete(key).then(function (deleted) {\n"
        "              if (deleted) replacedPrior = true;\n"
        "            });\n"
        "          }\n"
        "          return Promise.resolve();\n"
        "        })\n"
        "      );\n"
        "    }).then(function () {\n"
        '      return self.clients && typeof self.clients.claim === "function"\n'
        "        ? self.clients.claim()\n"
        "        : Promise.resolve();\n"
        "    }).then(function () {\n"
        '      if (!replacedPrior || !self.clients || typeof self.clients.matchAll !== "function") {\n'
        "        return;\n"
        "      }\n"
        '      return self.clients.matchAll({ type: "window" }).then(function (clients) {\n'
        "        clients.forEach(function (client) {\n"
        '          if (client && typeof client.postMessage === "function") {\n'
        '            client.postMessage({ type: "GIR_SW_UPDATED", version: CACHE_NAME, edition: EDITION_ID });\n'
        "          }\n"
        "        });\n"
        "      });\n"
        "    })\n"
        "  );\n"
        "});\n\n"
        "function isStaticAssetPath(pathname) {\n"
        '  if (pathname.indexOf("/assets/") === -1) return false;\n'
        '  if (/\\.json$/i.test(pathname)) return false;\n'
        '  return /\\.(?:css|js|svg|png|ico|woff2?)$/i.test(pathname);\n'
        "}\n\n"
        "function isKlineJsonPath(pathname) {\n"
        '  return pathname.indexOf("/assets/klines/") !== -1 && /\\.json$/i.test(pathname);\n'
        "}\n\n"
        "function isHtmlOrJsonRequest(request, pathname) {\n"
        '  if (request.mode === "navigate") return true;\n'
        '  return /(?:\\/|\\.(?:html?|json))$/i.test(pathname);\n'
        "}\n\n"
        "function offlineStatusResponse() {\n"
        '  return new Response("", { status: 503, statusText: "Offline" });\n'
        "}\n\n"
        "function offlineHtmlResponse(homeHref) {\n"
        '  const safeHref = String(homeHref || "./").replace(/"/g, "&quot;");\n'
        "  const body =\n"
        '    \'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">\' +\n'
        '    \'<meta name="viewport" content="width=device-width,initial-scale=1">\' +\n'
        '    "<title>离线提示 · 全球投研</title>" +\n'
        '    \'<style>body{font-family:system-ui,-apple-system,sans-serif;background:#f6f3ec;color:#141a24;display:grid;place-items:center;min-height:100vh;margin:0;padding:24px;}main{max-width:420px;background:#fff;border:1px solid #e2ddd2;border-radius:12px;padding:24px;}a{display:inline-block;margin-top:14px;padding:8px 16px;background:#141a24;color:#fff;text-decoration:none;border-radius:8px;}</style>\' +\n'
        '    "</head><body><main><h1>当前处于离线状态</h1>" +\n'
        '    "<p>该页面尚未缓存。恢复网络连接后请重试，或返回首页。</p>" +\n'
        '    \'<a href="\' + safeHref + \'">返回首页</a> <a href="">重新加载</a></main></body></html>\';\n'
        "  return new Response(body, {\n"
        "    status: 503,\n"
        '    statusText: "Offline",\n'
        '    headers: { "Content-Type": "text/html; charset=utf-8" },\n'
        "  });\n"
        "}\n\n"
        'self.addEventListener("fetch", function (event) {\n'
        "  const req = event.request;\n"
        '  if (!req || req.method !== "GET") return;\n'
        "  const url = new URL(req.url);\n"
        "  if (url.origin !== self.location.origin) return;\n\n"
        "  if (isStaticAssetPath(url.pathname)) {\n"
        "    event.respondWith(\n"
        "      caches.open(STATIC_CACHE).then(function (cache) {\n"
        "        return cache.match(req).then(function (cached) {\n"
        "          const networkPromise = fetch(req).then(function (resp) {\n"
        "            if (resp && resp.ok) {\n"
        "              cache.put(req, resp.clone()).catch(function () {});\n"
        "            }\n"
        "            return resp;\n"
        "          }).catch(function () {\n"
        "            return cached || offlineStatusResponse();\n"
        "          });\n"
        "          if (cached) {\n"
        "            event.waitUntil(networkPromise);\n"
        "            return cached;\n"
        "          }\n"
        "          return networkPromise;\n"
        "        });\n"
        "      })\n"
        "    );\n"
        "    return;\n"
        "  }\n\n"
        "  if (isKlineJsonPath(url.pathname)) {\n"
        "    event.respondWith(\n"
        "      caches.open(KLINE_CACHE).then(function (cache) {\n"
        "        return cache.match(req).then(function (cached) {\n"
        "          const networkPromise = fetch(req).then(function (resp) {\n"
        "            if (resp && resp.ok) {\n"
        "              cache.put(req, resp.clone()).catch(function () {});\n"
        "            }\n"
        "            return resp;\n"
        "          }).catch(function () {\n"
        "            return cached || offlineStatusResponse();\n"
        "          });\n"
        "          if (cached) {\n"
        "            event.waitUntil(networkPromise);\n"
        "            return cached;\n"
        "          }\n"
        "          return networkPromise;\n"
        "        });\n"
        "      })\n"
        "    );\n"
        "    return;\n"
        "  }\n\n"
        "  if (isHtmlOrJsonRequest(req, url.pathname)) {\n"
        "    event.respondWith(\n"
        "      caches.open(PAGE_CACHE).then(function (cache) {\n"
        '        return fetch(req, {cache: "no-cache"}).then(function (resp) {\n'
        "          if (resp && resp.ok) {\n"
        "            cache.put(req, resp.clone()).catch(function () {});\n"
        "          }\n"
        "          return resp;\n"
        "        }).catch(function () {\n"
        "          return cache.match(req).then(function (cached) {\n"
        '            if (req.mode === "navigate") {\n'
        '              if (!cached) return offlineHtmlResponse(new URL("./", self.location).href);\n'
        '              if (!(cached.headers.get("content-type") || "").includes("text/html")) return cached;\n'
        "              return cached.text().then(function (body) {\n"
        '                const notice = \'<aside role="status" style="padding:10px;text-align:center">离线缓存 · 资料日期以本页标注为准，联网后请刷新核对。</aside>\';\n'
        '                return new Response(body.replace(/<body\\b[^>]*>/i, "$&" + notice), {\n'
        '                  headers: {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}\n'
        "                });\n"
        "              });\n"
        "            }\n"
        "            if (cached) return cached;\n"
        "            return offlineStatusResponse();\n"
        "          });\n"
        "        });\n"
        "      })\n"
        "    );\n"
        "  }\n"
        "});\n"
    )


build_service_worker_js = render_service_worker_js

__all__ = [
    "_compute_pwa_asset_hash",
    "_png_chunk",
    "build_service_worker_js",
    "generate_brand_icon_png",
    "render_manifest_json",
    "render_service_worker_js",
]
