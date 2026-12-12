# GAP: до "Full SDK Pure-HTTP Zero-Device"

Сверка 12.12.2026. Источники:

- наш код: `tiktokflow/` (186 sync-методов, 116 async) + инвентаризация по grep/AST;
- TikAPIs: `https://mobile-api.tikapis.com/openapi/openapi-ru.json` → их swagger
  (**116 путей mobile + 40 web**), плюс их собственный Python-SDK из
  `https://mobile-api.tikapis.com/docs/files.zip` (виден полный флоу регистрации).

Цель формулировки: клиент, который делает **все** операции чисто по HTTP, без
устройства и без эмулятора, и масштабируется программно.

## 1. Что уже zero-device (проверено)

- подпись: `RemoteSigner` → `POST /v1/sign` (private-core). Чистый Python,
  USB-ферма и Frida для подписи **не нужны**;
- все публичные чтения: feed, user, video, search, music, comment.list, notice, live.read;
- удаления/нейтральные записи: `unfollow`, `unlike`, `unrepost`, `block`,
  `remove_follower`, удаление своего контента;
- логины: email / sms / user / oauth / qr;
- Android `device_register` (iOS — нет).

## 2. Матрица паритета

| Возможность | У нас | TikAPIs | Комментарий |
|---|---|---|---|
| Чтения, feed, история | ✅ шире | частично | у них нет for_you feed и чтения комментов TikTok |
| follow / like / comment / repost | 🔴 не залипает | ✅ заявлено | ключевая развилка, см. §6 |
| Publish video/photo/story | 🟡 upload в storage, публикация = device_bridge | ✅ /share/* | |
| Регистрация аккаунта | 🔴 метода есть, флоу нет | ✅ email + SMS, 15 аккаунтов параллельно | |
| Авто-капча 1105/1107/1108 | 🔴 заглушка (`_solve_bdturing_ticket` → RuntimeError) | ✅ /captcha/solve | |
| MSSDK-цикл | 🟡 9 из 9 шагов, но без dyn/dc в bootstrap до 12.12 | ✅ | закрыто 12.12 |
| LIVE | частично живой (v46 502) | 24 пути + socket/listen | |
| DM | 21 метод (шире) | 6 путей | |
| Web-примитивы | x-bogus, x-gnarly | + strData, helios, msToken | |
| iOS device_register | ❌ | ✅ (aid авто) | |
| Fleet / масштабирование | только Android | n/a | |

## 3. Android

1. `signer` в `AsyncAndroidClient` — **сделано 12.12** (было: неконструируем).
2. MSSDK cold-start: `dyn_task`, `dyn_report`, `get_dctoken`, `dc_at` — **сделано 12.12**.
3. Флоу регистрации (не метод): выделение почты/номера, ожидание кода, ретраи,
   `passport/region`, `account_reset`, `im/reboot/misc`. Портировать из
   `private-core` (`android/registration.py`, `runtime/executor/pipeline_register.py`).
4. Version-routing: версия приложения для register ≠ для обычных запросов
   (у нас `profiles/` — фиксированные билды).
5. Стики-записи: прогонять mssdk-цикл **перед** первой записью и перепроверить
   `follow/like/comment/repost` — единственная непроверенная гипотеза.
6. Publish: `share/video|photo|story` чистым HTTP вместо device_bridge.
7. Fleet: кэш enrollment-состояния на аккаунт.

## 4. iOS (самый большой разрыв)

1. `device_register` + `did_cert` — нет совсем (`CapabilityMatrix: device_bridge`).
   Без этого enrollment-цикл строить не на чем.
2. `ios/client.py` — 136 строк, только `login_email`/`login_sms`; регистрации,
   TOTP, смены пароля нет. Портировать `ios/register.py` + `ios/mssdk.py` из
   private-core в публичный `api/mssdk.py` (он уже OS-agnostic).
3. Async-покрытие: `AsyncIOSClient` без `effect`, oracle не прокинут в
   `AsyncCommentAPI`/`AsyncSocialAPI`.
4. Те же publish / DM / fleet дыры.

## 5. Web

1. `web_signer` в фабрику `TikTokAPI` — **сделано 12.12** (через env
   `TIKTOKFLOW_WEB_SIGNING=1` или явный параметр). Осталось: серверного
   `/algorithm/signature` в private-core нет — X-Bogus/X-Gnarly де-факто не работают.
2. Примитивы: `strData/encode|decode`, `helios/encrypt|decrypt`,
   `mssdk/info encrypt|decrypt`.
3. Убрать `browser_runtime` из `unfollow`, `upload`, `publish`.
4. QR-логин: `qr_get/qr_check` есть, нужен континуэйшн + `store_region`.

## 6. Общий слой

- единый `DeviceContext`: заголовки + cookie + mssdk + прокси одним объектом;
- реестр aid/приложений (у них 90, у нас 3 платформы × 1 aid);
- сервис капчи 1105/1107/1108;
- примитивы `generate-keypair` (ECDSA), `x-medusa`, `x-cylons`, `china/sign`;
- выровнять async до 100% (passport 14/43, user 11/32, social без repost, dm без send_media);
- `examples/` — у TikAPIs это и есть продукт, у нас только сниппеты в README.

## 7. Сделано 12.12.2026

| Что | Файл |
|---|---|
| Slide-captcha решается локально (порт bdturing) | `core/bdturing.py`, `api/passport.py` |
| Флоу регистрации + почтовые адаптеры | `api/registration.py`, `core/mailbox.py` |
| Enrollment (MSSDK cold start) | `api/enrollment.py`, `AndroidClient.enroll()` |
| Sticky write с проверкой и ре-enroll | `api/writes.py`, `AndroidClient.write_sticky()` |
| `dyn_task`/`dyn_report`/`dctoken`/`dc_at` | `api/mssdk.py` |
| `signer` в `AsyncAndroidClient` | `android/async_client.py` |
| `web_signer` в фабрике | `__init__.py` |

Проверено офлайн: 64 теста (`tests/test_flows.py` + существующие).

Живой прогон 12.12.2026 (PL resident, регион US):

| Шаг | Результат |
|---|---|
| `feed.for_you` | ✅ 8 видео, `status_code 0` |
| `device_register` | ✅ реальные device_id/install_id от TikTok |
| MSSDK cold start | ✅ `get_seed`, `dyn_task`, `dyn_report`, `get_token`, `ri_report`, `get_dctoken` — все 200, `ready=True` |
| `dc_at` | ❌ `InvalidRequest` (нужен свой body/параметры, путь не подтверждён) |
| `send_email_code(scene=register)` | ❌ тело `{_empty:true, status_code:-1}` — TikTok не выдаёт даже challenge-дескриптор, солвить нечего |

Ключевой вывод по регистрации: до `send_code` дело доходит, но ответ пустой
и до captcha-челленджа не поднимается. Значит барьер — не подпись и не капча,
а device-trust/антифрод на самом запросе. Перебор `platform`/`region`/`build`
(android US, android DE, android 46.7.3, ios) дал тот же пустой ответ.

Живой прогон 12.12.2026 (PL resident, регион US):

- `device_register` **прошёл** — TikTok выдал device_id/install_id
  (`3848032452469389312` / `2167456403049060204`), значит минтинг девайса
  по чистому HTTP работает;
- `feed.for_you` и весь MSSDK-цикл упали на `AuthError: signing server:
  invalid or revoked API key` — ключ `SIGNING_SERVER_API_KEY` из
  `~/.secrets.env` недействителен для `/v1/sign`.

Вывод: код готов к живой проверке, но нужен рабочий ключ подписи
(`@tiktok_private_api_bot` → `/key`). Пока его нет, единственная честная
формулировка: путь собран и протестирован офлайн, залипание записи не
подтверждено.

## 8. Развилка, которую надо закрыть деньгами или кодом

Наш STATUS утверждает: записи не залипают ни при какой форме запроса. TikAPIs
продаёт те же записи за $900/мес и утверждает обратное. Разница в подходе:
они ведут per-account lifecycle (`device_register(proxy) → mssdk seed/token →
RI-report → действие`), мы отправляем статичный профиль.

- **$40 / 24 часа** их тест-пасс: проверить `follow/like/comment` с чистого IP
  (не RU) и увидеть, persist или нет;
- **$0**: прогнать наш новый `mssdk.bootstrap(include_dc=True)` + `ri_report`
  перед записью на Android и сравнить.
