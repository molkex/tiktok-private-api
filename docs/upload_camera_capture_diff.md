# Живой захват публикации «галерея vs камера» — Pixel 4 (2026-12-24)

**Статус:** частичный захват. Парный захват `POST /aweme/v1/create/aweme/` и ImageX `x-context` **не получен**: публикация на активном аккаунте (store-region `ru`) блокируется на серверной политике VOD/TOS до этапа `create/aweme`. Ниже зафиксированы только фактически снятые данные и точный блокер (без токенов, cookie, ключей и идентификаторов устройства/аккаунта).

## 1. Что снято

Устройство: Pixel 4, Android 13, TikTok `48.2.4` (`com.zhiliaoapp.musically`), Frida attach-only, один аккаунт.

Сценарий: галерея → фото → экран публикации («Only you can see this post» / Only you) → Post.

### 1.1. Gallery-поток (фактические поля запросов)

1. Вход на экран публикации:
   - `GET /tiktok/v1/post/settings/?...`
   - `POST /aweme/v1/music/recommend/content/understanding/?photo_cnt=1&video_cnt=0&live_photo_cnt=0&shoot_way=direct_shoot&...`
2. Multipart-тело `music/recommend/content/understanding` (первый анализ при выборе фото и повтор после входа в редактор) содержит:
   - `content_source=upload`
   - `content_type=multi_photo` (первый запрос) / `content_type=photo_canvas` (второй запрос)
   - `file_type=zip`
   - `frame_file=` (пусто)
   - `understanding_key=<creation_id>_<unix_ms>`
   - `frame_file_binary` — zip с webp (содержимое не сохранялось в отчёт)
3. В логах приложения для этой же сессии:
   - `creationId=<uuid>` (один и тот же для редактора и пост-экрана)
   - `shootWay=direct_shoot`
   - `contentType=photo_canvas`
   - `enter_from=homepage_hot`, `enter_method=click_plus`
4. При нажатии Post:
   - `POST /aweme/v1/upload/authkey/?...` → HTTP 200, `status_code=0`; в ответе конфигурационные блоки `video_config`, `photo_upload_config`, `raw_photo_upload_config`, `img_config` и др. (ключи/токены не приводятся).
   - `GET /top/v1?Action=ApplyUploadInner&Region=RU&SpaceName=musical.ly&StoreRegion=RU&UseQuic=false&Version=2020-11-19&...`
   - ответ `HTTP 200`, `ResponseMetadata.Error = {"CodeN":30522,"Message":"Policy requirements, request blocked"}`.

### 1.2. Вспомогательная загрузка, которая прошла

Перед/рядом с основным Post-потоком приложение успешно выполняло отдельный ImageX/TOS-подобный цикл для `SpaceName=tiktok-ai-frame`:

- `GET /top/v1?Action=ApplyUploadInner&FileType=image&SpaceName=tiktok-ai-frame&UploadNum=1&Version=2020-11-19&...` → `200`, `Result.UploadAddress.StoreInfos[...]`
- `POST /upload/v1/tos-alisg-...` (HTTP/1.1, TOS upload host) → успешная загрузка кадра
- `POST /top/v1?Action=CommitUploadInner&SpaceName=tiktok-ai-frame&Version=2020-11-19&aid=null&...` → `200`, `Results[0].UriStatus=2000`

Это **не** основной media-upload фото/видео: запросы идут в VOD/TOS control-plane `top/v1`, а не в ImageX `ApplyImageUpload`/`CommitImageUpload`.

## 2. Блокер: почему нет `create/aweme` и `x-context`

1. Аккаунт и устройство в RU-регионе: `store_region=ru`, `store-country-code=ru`; в общих параметрах запросов `current_region=RU`, `residence=RU`, `op_region=RU`.
2. В локальном TNC-конфиге TTNet для RU была активна drop-правило `rule_id=257785`:
   - `contain_group`: `/top/v1`, `/video/openapi/`, `/aweme/v1/create/aweme`, `/aweme/v1/upload/authkey`
   - `drop=1`, `possibility=100`, `service_name="drop flow"`
   - клиент падал локально с `ERR_TTNET_TRAFFIC_CONTROL_DROP` (`net_error=-555`) **до сети**; приложение показывало баннер «Draft saved. You're in a region that doesn't allow posting.».
3. После локального отключения этого drop-правила (`drop=1` → `drop=0` в кэше TNC) запросы `upload/authkey` и `top/v1` ушли в сеть, но сервер VOD вернул `CodeN=30522` «Policy requirements, request blocked».
4. Попытка обойти клиентскими параметрами не помогла:
   - Frida-подмена `Region=RU` → `Region=US`, `StoreRegion=RU` → `StoreRegion=US` в query;
   - Frida-подмена общих параметров `current_region/residence/op_region` RU → US;
   - Frida-подмена cookie `store-country-code=ru` → `store-country-code=us` в `TTAndroidGetCookieUtil.getCookieHeader`.
   Во всех вариантах `ApplyUploadInner&SpaceName=musical.ly` для аккаунта возвращал тот же `CodeN=30522`; в ответе `upload/authkey` поля `video_config.uploadRegion` и `video_config.userStoreRegion` оставались `RU` (значения задаются сервером по аккаунту, не по query/cookie клиента).

**Следствие:** `POST /aweme/v1/create/aweme/` не отправляется; заголовок `x-context` в снятом трафике отсутствует (все запросы к `top/v1`/`upload/authkey` проверены — ключа `x-context` нет). `ImageX ApplyImageUpload`/`CommitImageUpload` также не наблюдались.

## 3. Камера vs галерея

Парный захват «с камеры» не выполнен: на том же RU-аккаунте публикация блокируется тем же серверным `CodeN=30522` до `create/aweme` и до ImageX control-plane. Сравнивать нечего: точные `shoot_way`/`content_source`/`tracking_events`/`is_record`/`camera_type`/`x-context` для камеры в живом трафике не получены. Значения из текущего SDK (`DEFAULT_PHOTO_SHOOT_WAY="direct_shoot"`, `DEFAULT_PHOTO_CONTENT_SOURCE="upload"`, хардкод `x-context`) остаются непроверенными на живом камера-потоке.

## 4. Наблюдение по `x-context` в коде 48.2.4 (офлайн, для контекста)

В decompile 48.2.4 (`X.1Xs9` / `WaveUploadVideoTask`) есть сборка заголовка `X-CONTEXT`:

```text
map = {
  shoot_way, content_type, aweme_type, is_retry, is_story, privacy_type
}
headers["X-CONTEXT"] = json(03PN.LIZIZ(), map)
```

Она выполняется только при включённой AB-настройке (`1TV4`) и только для соответствующего video-upload task. В нашем живом gallery-потоке (`photo_canvas`) заголовок не появился ни на одном запросе.

## 5. Рекомендация для следующего захвата

1. Использовать аккаунт с не-RU store-region (или поднять устройство/аккаунт в разрешённом регионе) — иначе серверный `CodeN=30522` не обходится клиентскими параметрами.
2. На чистом аккаунте снять пару: gallery-фото → Post и camera-фото → Post; сохранить:
   - `POST /aweme/v1/create/aweme/` (поля формы: `shoot_way`, `content_source`, `tracking_events`, `is_record`, `camera_type`, `creation_id`, `c2pa_info` и др.);
   - control-plane ImageX (`ApplyImageUpload`/`CommitImageUpload` или фактический `top/v1`) с заголовком `x-context`.
3. После этого обновить `tiktokflow/api/upload.py` (пресеты `gallery`/`camera`) и тесты паритета.
