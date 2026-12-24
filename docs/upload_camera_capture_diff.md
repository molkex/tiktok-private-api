# Живой захват публикации «галерея vs камера» — Pixel 4 (2026-12-24)

**Статус:** парный захват получен. Через PL-прокси (Warsaw) публикация прошла: сняты `POST /aweme/v1/create/aweme/` и весь control-plane ImageX (`top/v1`) для фото из галереи и фото с камеры; посты появились в профиле/ленте. Ниже — точный diff полей без токенов, cookie, ключей и идентификаторов аккаунта/устройства.

**Окружение:** Pixel 4, Android 13, TikTok `48.2.4` (`com.zhiliaoapp.musically`), один аккаунт. Локальный TNC drop-rule для RU был отключён (как в W43); egress — PL-прокси. На устройстве поднимался `127.0.0.1:10809` (HTTP→SOCKS5) + `adb reverse tcp:10809 tcp:10809` + `settings put global http_proxy 127.0.0.1:10809`; после захвата `http_proxy` сброшен в `""`, reverse и бридж удалены.

## 1. Поток запросов

Оба сценария (галерея и камера) идут одним и тем же фото-путём:

1. `POST /aweme/v1/upload/authkey/`
2. `GET /top/v1?Action=ApplyImageUpload&FileType=image&ServiceId=photomode&UploadNum=1&Version=2018-08-01&...`
3. загрузка байтов фото на TOS
4. `POST /top/v1?Action=CommitImageUpload&ServiceId=photomode&Version=2018-08-01&...`
5. **`POST /aweme/v1/create/aweme/`** (тело: `application/x-www-form-urlencoded`, `Content-Encoding: gzip`)
6. `GET /top/v1?Action=ApplyUploadInner&FileType=image&SpaceName=aweme_photo_raw_frame&...`
7. `POST /top/v1?Action=CommitUploadInner&SpaceName=aweme_photo_raw_frame&...`

Плюс вспомогательные загрузки `top/v1` для `SpaceName=tiktok-ai-frame` (не основной media-upload).

В окне захвата галереи приложение отправило два `create/aweme` с одинаковым набором полей источника (разные `creation_id`/медиа; `retry_type=1` и `retry_type=0`). Для камеры — один `create/aweme`.

## 2. Точный diff `create/aweme` (галерея vs камера)

| Параметр | Галерея (фото) | Камера (фото) | Где в запросе |
|---|---|---|---|
| `shoot_way` | `direct_shoot` | `direct_shoot` | top-level form |
| `content_source` | `upload` | `shoot` | **только внутри JSON `tracking_events`**; top-level поля нет в обоих |
| `tracking_events` | `{"content_source":"upload","music_id":"<id>","prop_selected_from":"","last_group_id":"<id>","from_item_id":"-1","follow_up_last_item_id":""}` | `{"content_source":"shoot","music_id":"<id>","prop_selected_from":"","last_group_id":"<id>","from_item_id":"-1","follow_up_last_item_id":""}` | top-level form, JSON-строка |
| `is_record` | отсутствует | отсутствует | поля нет в обоих |
| `camera_type` | отсутствует | отсутствует | поля нет в обоих; вместо него `use_camera_type=1`, `camera=0`, `camera_compat_level=0` в обоих |
| `beautify_used` / `beautify_info` | `0` / нет поля | `1` / есть JSON-массив из 17 пресетов (`Smooth`, `Shape`, `Contrast`, `Lips`, … `Degree`) | top-level form |
| `original` | `0` | `1` | top-level form |
| `all_creation_used_functions` | `select_music` | `beautify_used,select_music` | top-level form |
| `all_editor_pro_used_functions` | `""` | `""` | top-level form |
| `now_media_type` | `post` | `photo` | top-level form |
| `c2pa_info` | `aigc_src="meta_contain_c2pa"`, `first_src/last_src="Google LLC"`, `aigc_percentage_type=2`, `dedup_err="0"` | `aigc_src=""`, `dedup_err=""`, `first_src=""`, `aigc_percentage_type=0`, `total_err=0` | top-level form, JSON-строка |
| `aigc_info` | `{"aigc_label_type":2}` | `{"aigc_label_type":0}` | top-level form |
| `misc_info` / `music_type` | есть / `1` | нет / отсутствует | top-level form |
| `countdown_list` | `""` | `[0]` | top-level form |
| `aweme_type` / `content_type` | `150` / `multi_photo` | `150` / `multi_photo` | top-level form |
| `image_content_type` / `pic_cnt` / `video_cnt` / `mixed_type` | `4` / `1` / `0` / `0` | `4` / `1` / `0` / `0` | top-level form |
| `is_private` / `tab_name` / `use_camera_type` / `camera` / `camera_compat_level` | `0` / `photo` / `1` / `0` / `0` | `0` / `photo` / `1` / `0` / `0` | top-level form |
| `x-context` | **заголовка нет** | **заголовка нет** | не отправлялся ни в одном запросе |

Динамические значения (`music_id`, `last_group_id`, `creation_id`, URI, размеры изображения, длительности) в таблице заменены на `<id>`; они не являются источником различия галерея/камера.

## 3. ImageX `x-context`

В живом трафике `48.2.4` для фото-карусели заголовок `x-context` **не отправляется нигде**:
- его нет на `POST /aweme/v1/create/aweme/`;
- его нет на `upload/authkey`;
- его нет ни на одном `top/v1` (`ApplyImageUpload`, `CommitImageUpload`, `ApplyUploadInner`, `CommitUploadInner`, `tiktok-ai-frame`).

Вместо него в `top/v1` наблюдаются заголовки:
- `x-tt-vod-file-type: image`
- `x-tt-vod-space-name: photomode` / `aweme_photo_raw_frame` / `tiktok-ai-frame`

Следовательно, захардкоженный в SDK `x-context` для `VOD_SERVICE_IMAGEX` не соответствует наблюдаемому photo-flow 48.2.4; для фото-карусели заголовок можно не отправлять (или слать только для видео-задачи, где он генерируется приложением).

## 4. Практические выводы для SDK

1. `shoot_way` в обоих фото-потоках остаётся `direct_shoot` — по нему галерея и камера не различаются.
2. Единственный стабильный признак источника в `create/aweme` — `tracking_events.content_source`: `"upload"` для галереи, `"shoot"` для камеры.
3. Камера дополнительно включает `original=1`, `beautify_used=1`, `all_creation_used_functions="beautify_used,select_music"`, `beautify_info`, `now_media_type="photo"`, `aigc_info.aigc_label_type=0`, `c2pa_info` пустой; галерея — `original=0`, `beautify_used=0`, `all_creation_used_functions="select_music"`, `now_media_type="post"`, C2PA-метаданные, `aigc_label_type=2`.
4. Полей `is_record` и `camera_type` в photo-flow 48.2.4 нет; есть только `use_camera_type=1` + `camera=0` + `camera_compat_level=0`.
5. `tracking_events` в photo-flow 48.2.4 не содержит `record_result` (в отличие от старого пресета SDK) и содержит ключи `content_source`, `music_id`, `prop_selected_from`, `last_group_id`, `from_item_id`, `follow_up_last_item_id`.
6. ImageX control-plane для фото идёт через `top/v1` с `Action=ApplyImageUpload/CommitImageUpload` и `ServiceId=photomode`, `Version=2018-08-01`; `x-context` не отправляется.
