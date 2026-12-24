# Аудит поддержки загрузки «с камеры» vs «из галереи» (`public-sdk`)

Дата аудита: 2026-12-24 (офлайн-ревизия ветки `public-sdk`, без живых HTTP-запросов).

## 1. Итог

В `public-sdk` **нет** зафиксированных констант, enum-ов, захватов или тестов с точными wire-значениями для публикации видео и фото-каруселей «с камеры» vs «из галереи». Чтобы не выдумывать недостоверные значения вслепую:

- поведение по умолчанию для `upload_video` и `upload_photo` (sync и async) **не изменено** (100% обратная совместимость);
- текущие захардкоженные значения для фото-карусели вынесены в константы `DEFAULT_PHOTO_SHOOT_WAY`, `DEFAULT_PHOTO_CONTENT_SOURCE`, `DEFAULT_PHOTO_RECORD_RESULT` в `tiktokflow/api/upload.py`;
- добавлены расширяемые pure-хелперы `build_tracking_events(...)` и `apply_creation_source_overrides(...)` (без догадок о значениях для `camera`) и unit-тесты в `tests/test_upload_camera_source.py`.

## 2. Проверенные файлы

- `tiktokflow/api/upload.py` — общий sync `UploadAPI` и pure payload builders (`_build_video_create_params`, `_build_photo_create_params`, `_build_vod_request_spec`, `_build_put_object_spec`).
- `tiktokflow/api/async_endpoints.py` — `AsyncUploadAPI`, переиспользует те же pure builders из `upload.py`.
- `tiktokflow/api/direct_post.py` — официальный OAuth Content Posting API (`DirectPostAPI`, `AsyncDirectPostAPI`).
- `tiktokflow/android/upload.py` — thin shim (`from ..api.upload import *`).
- `tiktokflow/ios/client.py`, `tiktokflow/ios/async_client.py` — используют общие `UploadAPI` / `AsyncUploadAPI` без iOS-оверрайдов.
- `tiktokflow/core/media.py` — валидация видео (`ftyp` + опциональный `ffprobe`); EXIF/метаданные съёмки не читаются и не изменяются.
- `examples/upload_video_proxy.py` — тонкая CLI-обёртка над `upload_video` / `upload_photo`.
- `tests/test_upload_payload_parity.py`, `tests/test_async_upload.py`, `tests/test_photo_mode_example.py`, `tests/test_direct_post.py`.

## 3. Что фактически отправляется сейчас

| Путь | Эндпоинт / заголовок | Поля источника / съёмки |
|---|---|---|
| `upload_video` (`_build_video_create_params`) | `POST /aweme/v1/create/aweme/` | Только `video_id`, `markup_text`, `text`, `text_extra`, `is_hash_tag`, `is_private`, `initial_privacy_status`, `item_comment`, `item_duet`, `item_stitch`, `item_react`, `creation_id` (всегда `uuid4()`), `new_sdk=1`, `cover_tsp`, опц. `video_width`, `video_height`, `music_id`. **Нет** `shoot_way`, `content_source`, `tracking_events`, `is_record`, `camera_type`, `original`, `all_creation_used_functions`, `c2pa_info`. |
| `upload_photo` (`_build_photo_create_params`) | `POST /aweme/v1/create/aweme/` (`CREATE_PHOTO` — alias на `CREATE_AWEME`) | Захардкожено: `shoot_way="direct_shoot"`, `tracking_events={"record_result":"video","content_source":"upload","from_item_id":"-1","follow_up_last_item_id":""}`, `all_creation_used_functions="high_quality_upload"` (или `"select_music,high_quality_upload"` при наличии `music_id`), `original=0`, `has_original_audio=0`, `has_original_vframe=1`, `beautify_used=0`, `low_light_opt=1`, `is_original_filter=1`, `filter_value=1`, `c2pa_info` (пустые `first_src`/`last_src`/`aigc_src`, `is_tiktok=false`, `is_capcut=false`), `creation_id` (на iOS с числовым `device_id`: `{did}{YYYYMMDDHHMMSS}`, на Android: `uuid4()`). **Нет** `is_record`, `camera_type`, `camera_pos`/`camera_lens`. |
| ImageX control-plane (`_build_vod_request_spec`, `VOD_SERVICE_IMAGEX`) | Заголовок `x-context` | Захардкожено: `{"aweme_type":150,"shoot_way":"direct_shoot","is_story":0,"privacy_type":0,"is_retry":0,"content_type":"multi_photo"}`. |
| VOD control-plane (`_build_vod_request_spec`, `VOD_SERVICE_VOD`) | `/top/v1` | Заголовок `x-context` не отправляется. |
| Data-plane (`_build_put_object_spec`) | `POST https://{UploadHost}/upload/v1/{StoreUri}` | Сырые байты файла без чтения, правки или удаления EXIF / QuickTime метаданных. |
| `DirectPostAPI` / `AsyncDirectPostAPI` | `POST https://open.tiktokapis.com/v2/post/publish/video/init/` | `source_info.source = "FILE_UPLOAD"`. Официальный OAuth API не поддерживает режим «с камеры» (только `FILE_UPLOAD` или `PULL_FROM_URL`), фото-каруселей в этом клиенте нет. |

## 4. Обнаруженные несоответствия в текущих payload'ах

1. В `upload_photo` одновременно передаются `shoot_way="direct_shoot"` (обычно относится к записи/камере) и `tracking_events.content_source="upload"` + `all_creation_used_functions="high_quality_upload"`.
2. В `upload_photo` поле `tracking_events.record_result` захардкожено как `"video"`, хотя публикуется фото-карусель (`aweme_type=150`, `photo_mode=1`, `mix_type="photo"`).
3. В ImageX-заголовке `x-context` захардкожены `shoot_way="direct_shoot"` и `privacy_type=0` (даже когда пользователь передал `privacy=1/2/4`).
4. В docstring `upload_video` прямо отмечено: *"the exact winning field set is still being pinned down"*.

Все четыре особенности сохранены без изменений, чтобы не сломать существующие контракты до появления верифицированного захвата.

## 5. Недостающие поля и что нужно верифицировать перед добавлением `from_camera` / `content_source`

Чтобы честно и безопасно добавить пресет `camera` (наряду с `upload`/`gallery`) для Android и iOS:

1. **`shoot_way`** — точные значения для камеры vs галереи (и нужно ли разделять видео и фото) в `create/aweme` и заголовке `x-context`.
2. **`content_source`** — где именно ожидается поле (только внутри JSON `tracking_events`, на верхнем уровне формы или в обоих местах) и точная строка для камеры (не угадывать между `"shoot"` / `"camera"` / `"record"` и т.д.).
3. **`tracking_events.record_result`** — точные значения для видео-с-камеры, фото-с-камеры и фото-из-галереи.
4. **Флаги камеры и оригинальности** — наличие, типы и допустимые значения `is_record`, `camera_type`, `camera_pos` / `camera_lens`, `original`, `has_original_audio`, `origin_volume`, `segment_count`, `segment_durations`, `file_fps`.
5. **`all_creation_used_functions`** — должен ли исчезать `"high_quality_upload"` для съёмки с камеры и какие функции записывает приложение.
6. **`c2pa_info` / `aigc_info`** — отличия структуры при съёмке нативной камерой vs импорте из галереи.
7. **`creation_id`** — подтверждение формата на Android и iOS (`uuid4` vs `{did}{timestamp}`) для camera-flow.
8. **Метаданные медиафайла (EXIF / QuickTime `moov`/`udta`/`meta`)** — проверяет ли TikTok теги устройства/съёмки (Make/Model/CreateDate/Software/encoder) в самих байтах файла, помимо параметров запроса.
9. **Паритет платформ** — отличия `create/aweme` между актуальными билдами Android (46.x–48.x) и iOS (48.0.0).

## 6. План внедрения после снятия захватов

1. Снять по паре реальных `POST /aweme/v1/create/aweme/` (и заголовков ImageX `x-context`) на Android и iOS:
   - видео из галереи vs видео с камеры;
   - фото-карусель из галереи vs фото с камеры.
2. Зафиксировать дифф полей и добавить проверенный словарь пресетов в `tiktokflow/api/upload.py` (без ломки текущих дефолтов).
3. Подключить пресет к `_build_video_create_params`, `_build_photo_create_params` и `_build_vod_request_spec` через уже подготовленный `apply_creation_source_overrides(...)`, добавить опциональный keyword-only параметр в `UploadAPI` и `AsyncUploadAPI` и покрыть unit-тестами паритета.
