# tiktok-private-api — паспорт проекта

> Обновлено 2026-12-07. Подробная карта архитектуры — в [AGENTS.md](../AGENTS.md) и [docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md).

**Что это.** Канонический публичный Python SDK приватного API TikTok (`pip install tiktok-private-api`, пакет `tiktokflow`), расположен в `/Users/maksimtkachuk/tiktok/public-sdk` (симлинк `/Users/maksimtkachuk/tiktok-private-api`), построен на архитектуре **Adaptive Magic** (`core/`, `profiles/`, `transport/`, `api/`, `ios/` 48.0.0 + `AsyncIOSClient`, `android/`, `web/`). С 2026-12-05 развивается напрямую здесь, отдельно от приватного репозитория `/Users/maksimtkachuk/tiktok/private-core` (`molkex/tiktok-private-api-core`).

**Где приватная часть.** Signing server (`https://sign.54-38-243-162.nip.io`, `tiktokflow/server/`), серверная криптография (`argus.py`, `guard.py`, `ladon.py`, `ttencrypt.py`), USB iPhone zero-touch ферма (`tools/ios_spoof/`) и оркестратор `hybrid_oracle` находятся в `/Users/maksimtkachuk/tiktok/private-core` (симлинк `/Users/maksimtkachuk/openTikTok`).

**Правила.** Ветка `agent/*` + PR, мерж — после «да» владельца. Пути из `policy.yml → owner_only` (`tiktokflow/android/`, `tiktokflow/ios/device.py`) требуют осторожности. Никаких секретов, токенов, прокси-кредов в этом репо быть не должно.

## Проверка
- `python3 -m unittest discover -s tests -v`
- `python3 -c "import tiktokflow; print(tiktokflow.__version__)"`
