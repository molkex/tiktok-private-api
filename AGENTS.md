# AGENTS.md — `tiktok-private-api` (Public SDK)

## 1. Два репозитория: не путать

Этот репозиторий (`/Users/maksimtkachuk/tiktok-private-api`, remote `molkex/tiktok-private-api`) — **публичный клиентский Python SDK** (`pip install tiktok-private-api`, пакет `tiktokflow`).

| Репо | Путь на диске | GitHub (`origin`) | Роль (Source of Truth) | Секреты |
|---|---|---|---|---|
| **Public SDK** *(это репо)* | `/Users/maksimtkachuk/tiktok/public-sdk` (симлинк `/Users/maksimtkachuk/tiktok-private-api`) | `molkex/tiktok-private-api` | Клиентский SDK: *Adaptive Magic* (`core/`, `profiles/`, `transport/`, `api/`, `ios/`, `android/`, `web/`), `AsyncIOSClient`, `SessionBundle`, `audit_device` | **НИКОГДА** |
| **Private Core & Infra** | `/Users/maksimtkachuk/tiktok/private-core` (симлинк `/Users/maksimtkachuk/openTikTok`) | `molkex/tiktok-private-api-core` | Приватная криптография и инфраструктура: `tiktokflow/server/` (prod `/v1/sign`), `argus.py`/`guard.py`/`ladon.py`, `tools/ios_spoof/` (USB iPhone farm `:8910`), `tiktokflow/hybrid_oracle/`, `runtime/`, `frida/`, `ops/` | ДА (git-ignored) |

**Критично про синхронизацию:** начиная с `2026-12-05` (архитектура *Adaptive Magic*, коммит `18259b8`), публичный SDK развивается **напрямую в этом репозитории**, а не через экспорт из `private-core`. Внутри `private-core/tiktokflow/` лежит устаревшая pre-Adaptive-Magic копия клиентских файлов (без `core/`, `profiles/`, iOS `48.0.0`, `AsyncIOSClient`).
- Если задача про клиентский SDK (запросы, заголовки, `IOSDevice`, `AndroidClient`, `AsyncIOSClient`, `WebClient`, `core/`, `profiles/`, `transport/`, `api/`) — **работать здесь**, в `/Users/maksimtkachuk/tiktok/public-sdk`.
- Если задача про сервер подписи (`/v1/sign`, `X-Argus`, `BDTicketGuard`), USB-ферму iPhone (`tools/ios_spoof`), `hybrid_oracle`, `frida`, `redroid` — **переходить в `/Users/maksimtkachuk/tiktok/private-core`**.

## 2. Архитектура пакета `tiktokflow/` (7 изолированных слоёв)

- `tiktokflow/__init__.py` — единая фабрика `TikTokAPI(...)` (`platform="android" | "ios" | "web"`, `auto_geo`, `strict_audit`).
- `tiktokflow/core/` — общие примитивы без привязки к ОС:
  - `constants.py` — `TIKTOK_AID`, `API_BASE`, `SEARCH_BASE`, `DEVICE_REGISTER_URL`.
  - `region.py` — единая таблица регионов `REGION_TABLE`, `DEFAULT_CARRIERS`, `IDC_BASE_URLS`, `IDC_DOMAIN_SELECTION`, `live_utc_offset_seconds()`. Никаких молчаливых дефолтов `"US"`/`"alisg"`.
  - `geo.py` — `detect_geo_from_proxy()` (IP → регион, таймзона, ISP/carrier, `mcc_mnc`).
  - `session.py` — `SessionBundle`: загрузка/гидратация сессий (`dict`, JSON, `.env`, cookies), проброс `guard_priv_d`.
  - `hardware.py` — `detect_connected_ios()` / `detect_connected_android()`.
  - `audit.py` — `audit_device()`, `audit_web_headers()` (`strict_audit=True`).
  - `capabilities.py` — `CapabilityMatrix` (`pure_http` vs `device_bridge` vs `browser_runtime`).
  - `ratelimit.py`, `proto_decode.py`, `crypto/protobuf.py` — лимитер и protobuf-декодеры.
- `tiktokflow/profiles/` — версионированные билды (`ios.py` включая `48.0.0` / `480032`, `android.py`, `web.py`).
- `tiktokflow/transport/` — общий HTTP/2-транспорт и подпись (`base.py` `MobileTransport`, `async_base.py` `AsyncMobileTransport`, `signer.py` `RemoteSigner`/`AsyncRemoteSigner`).
- `tiktokflow/api/` — 13 общих endpoint-модулей (`feed`, `user`, `video`, `upload`, `search`, `comment`, `social`, `music`, `notice`, `passport`, `live`, `dm`, `effect`) + `async_endpoints.py`.
- `tiktokflow/ios/` — **строго iOS**: `IOSDevice`, `IOSTransport`, `IOSClient`, `AsyncIOSTransport`, `AsyncIOSClient` (не импортирует `android` или `web`).
- `tiktokflow/android/` — **строго Android**: `Device`, `AndroidTransport`, `AndroidClient`, `AsyncAndroidTransport`, `AsyncAndroidClient`, `register.py`, `fleet.py` + тонкие compatibility-шимы для старых импортов.
- `tiktokflow/web/` — **строго Web**: `WebClient` (`desktop`, `mobile_ios`, `mobile_android`) + `scraper.py` (не импортирует `ios` или `android`).

Подробнее: `docs/ARCHITECTURE.md` и `.agent/PROJECT.md`.

## 3. Жёсткие правила для агентов

1. **Никаких секретов, токенов, паролей, приватных ключей и URL прокси с кредами** в коде, тестах, коммитах и логах.
2. **Проверяй `owner_only` в `.agent/policy.yml`**: крипто-примитивы и эмуляция отпечатка требуют особой осторожности.
3. **Соблюдай границы платформ (`tests/test_platform_isolation.py`):** `ios/`, `android/` и `web/` не должны перекрёстно импортировать друг друга — общий код кладётся в `core/`, `transport/` или `api/`.
4. **Запуск тестов после правок:**
   ```bash
   python3 -m unittest discover -s tests -v
   ```
   (в этом репо тесты используют `unittest`: `tests/test_adaptive_magic.py` и `tests/test_platform_isolation.py`).
5. **Прод signing server** (`https://sign.54-38-243-162.nip.io`) живёт и деплоится из `/Users/maksimtkachuk/tiktok/private-core` (симлинк `~/openTikTok`), НЕ из этого репозитория.
