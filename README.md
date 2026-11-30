# Khung video thuyết trình nhóm: 「ベトナムの最近の若者」

`build.py` đọc `config.json` và các clip trong `clips/`, rồi xuất ra `out.mp4` (1920×1080, 30fps, H.264 + AAC).

> **Quy tắc nội dung:** script **không** viết, dịch hay sửa chữ nào. Nó không nhận dạng giọng nói, không tự tạo phụ đề, không đọc chữ bằng giọng máy (TTS).
> Mọi chữ trên màn hình được lấy nguyên văn từ `config.json`. Ô nào để trống `""` sẽ hiện **【điền】** (màu cam) để nhóm dễ thấy.
> Chữ tiếng Nhật duy nhất điền sẵn là tên chủ đề của đề bài `ベトナムの最近の若者`. Các lời tiếng Nhật còn lại nhóm tự gõ vào config.

## 1. Cài đặt (làm 1 lần)

- **Python 3.9 trở lên**
- **ffmpeg** (phải gõ được lệnh `ffmpeg` trong terminal)
  - Windows: `winget install Gyan.FFmpeg` (xong thì mở lại terminal)
  - macOS: `brew install ffmpeg`
- Thư viện Python:

```bash
pip install -r requirements.txt
```

`opencv-python-headless` không bắt buộc. Có nó thì script tự tìm mặt để crop clip quay dọc và ảnh chân dung. Không có thì script lấy giữa khung (chỉnh tay bằng `focus`, xem mục 4).

Font Noto Sans JP đã có sẵn trong `fonts/`. Nếu bị xoá, script sẽ tự tải lại.

## 2. Đặt file

```
clips/   trung.mp4  quocanh.mp4  bach.mp4  bao.mp4  phuong.mp4  group_open.mp4  group_end.mp4
photos/  trung.jpg  quocanh.jpg  bach.jpg  bao.jpg  phuong.jpg   (ảnh chân dung, hiện ở slide mở đầu)
         bao_screentime.jpg                                      (ảnh chụp Screen Time của Bảo)
```

- Đặt đúng **tên** file. Đuôi khác cũng được (`trung.mov`, `bao_screentime.png`...), script tự tìm.
- Quay ngang hay quay dọc đều được. Script tự phóng to và cắt quanh mặt, không làm méo hình. Nên quay từ ngực trở lên.
- **Clip nào chưa có**, script tự tạo clip giữ chỗ màu xám dài 50 giây, có dòng "CHÈN VIDEO: tên file" và đồng hồ chạy (để canh mốc thời gian).
- **Độ dài mỗi cảnh = độ dài clip thật.** Muốn cắt bớt đầu/cuối thì cắt clip trước khi bỏ vào `clips/`.
- Âm lượng các clip được chuẩn hoá cho đều nhau (loudnorm). Giữ nguyên tiếng gốc, mặc định không có nhạc nền.
- Chuyển cảnh 0,4 giây chỉ áp dụng cho hình: cảnh mới hiện dần lên trên khung cuối của cảnh trước. Tiếng không bị cắt và không bị chồng lên nhau.

## 3. Sửa `config.json`

Mở bằng VS Code hoặc Notepad, lưu ở dạng **UTF-8**. Chỉ sửa phần nằm giữa hai dấu nháy kép `"..."`.

| Cần điền | Ở đâu trong config | Hiện ở đâu |
|---|---|---|
| Tên nhóm | `group.name` | slide mở đầu, bảng tên clip cả nhóm, thẻ kết luận, màn cảm ơn |
| Họ tên đầy đủ | `members.<người>.full_name` | bảng tên (suốt lúc người đó nói), slide thành viên |
| Tên tiếng Nhật (nếu muốn) | `members.<người>.name_jp` | cạnh họ tên. Để trống thì ẩn |
| Tên phần phụ trách | `scenes[...].part_title` | thanh trên, bảng tên, thẻ tiêu đề phần |
| Nhãn cảnh cả nhóm | `scenes[opening/ending].label` | thanh trên + bảng tên của clip cả nhóm |
| Chú thích số 54.000.000 | `scenes[trung].graphics[0].data.caption` | dưới con số |
| **Nguồn số liệu** | `"source"` của từng biểu đồ | dòng `Nguồn: ...` ở chân thẻ |
| **Kết luận của nhóm** | `scenes[phuong].graphics[1].data.heading` và `.text` | thẻ kết luận lớn cuối phần Phương |
| Lời cảm ơn | `scenes[ending].thanks_text` | màn cuối |

Mỗi lần chạy, script in ra danh sách **TRƯỜNG CHƯA ĐIỀN** để nhóm biết còn thiếu gì.

### Mốc thời gian của ảnh/biểu đồ

Mỗi phần tử trong `graphics` có dạng:

```json
{ "type": "bar", "start": 10, "end": 28, "data": { ... }, "source": "" }
```

- `start` và `end` tính **bằng giây, từ đầu clip của người đó**. Mở clip bằng trình xem video, thấy người nói nhắc tới số liệu ở giây nào thì ghi giây đó.
- Số âm thì tính ngược từ cuối clip: `"start": -15` nghĩa là hiện 15 giây trước khi hết clip. Thẻ kết luận đang dùng cách này.
- `"end": null` nghĩa là hiện tới hết cảnh.
- Lúc không có biểu đồ nào, ô bên phải tự hiện thẻ tiêu đề phần.

### Các loại `type`

| type | data | Ghi chú |
|---|---|---|
| `number` | `value`, `caption`, `thousands_sep`, `prefix`, `suffix`, `count_seconds` | số lớn, có hiệu ứng đếm lên |
| `bar` | `title`, `highlight`, `bars: [{label, value, highlight}]`, `note`, `value_suffix` | cột bắt đầu từ 0, cao đúng tỉ lệ `value` |
| `people` | `filled`, `total`, `big_text`, `title` | vẽ `total` hình người, tô màu `filled` hình |
| `survey` | `text_before`, `number`, `text_after`, `image`, `caption` | thẻ khảo sát + ô ảnh |
| `pie` | `title`, `total`, `unit`, `center_text`, `slices: [{label, value, color}]` | góc từng phần đúng tỉ lệ; báo lỗi nếu tổng ≠ `total` |
| `conclusion` | `heading`, `text` | thẻ kết luận lớn |
| `image` | `file`, `caption`, `fit` (`cover`/`contain`) | ảnh minh hoạ. `source` để trống thì ẩn |
| `text` | `title`, `lines: [...]` | thẻ chữ có gạch đầu dòng |

Ví dụ thêm ảnh học nhóm vào phần Quốc Anh từ giây 30 tới giây 40 (thêm vào mảng `graphics`, nhớ dấu phẩy giữa các phần tử):

```json
{ "type": "image", "start": 30, "end": 40, "data": { "file": "photos/quocanh_1.jpg", "caption": "" }, "source": "" }
```

**Biểu đồ cột của Quốc Anh:** con số "tăng 20%" đang được vẽ dưới dạng chỉ số (2023 = 100, 2024 = 120). Nếu nguồn của nhóm có số liệu thật (ví dụ tỷ USD) hoặc so với năm khác, hãy sửa `bars` và `note`.

### Phụ đề (tuỳ chọn, nhóm tự gõ)

```json
"subtitles": [ { "start": 1.0, "end": 4.5, "text": "..." } ]
```

Khi có phụ đề, khung tự chừa một dải ở đáy màn hình, nên phụ đề không bao giờ che người nói.

### Thứ tự cảnh, màu, thời lượng slide

- Muốn đổi thứ tự cảnh thì đổi thứ tự trong mảng `scenes`. Số "2 / 5" tự đánh lại.
- Màu nhấn của từng người nằm ở `members.<người>.color`.
- `title_seconds`, `members_seconds`, `thanks_seconds` là số giây của các slide.
- Tìm mặt chưa chuẩn thì đặt tay, ví dụ `"focus": {"x": 0.5, "y": 0.3}` (0 = trái/trên, 1 = phải/dưới, là vị trí mặt trong clip gốc). `"zoom": 1.2` để phóng to thêm.
- Nhạc nền (mặc định tắt): đặt `music.enabled` thành `true`, `music.file` là `"music.mp3"`, `music.volume` là `0.05`.

## 4. Chạy

```bash
python build.py --preview
```

Lệnh này chỉ xuất ảnh tĩnh từng cảnh vào `preview/`, chụp lúc đang hiện biểu đồ. Xem nhanh tất cả trong `preview/_tong_quan.png`. **Duyệt bố cục bằng ảnh này trước khi render full.**

```bash
python build.py
```

Lệnh này render ra `out.mp4`. Lần đầu mất vài phút. Những lần sau, cảnh nào không đổi sẽ được lấy lại từ `build/`, nên nhanh hơn nhiều.

Sửa config xong thì chỉ cần chạy lại lệnh trên.

### Mỗi lần chạy, script tự kiểm tra

- **Bảng thời lượng** từng cảnh và tổng. Cảnh báo nếu tổng < 3:00 hoặc > 5:00, có người nói < 30 giây, hoặc người nói lâu nhất dài hơn 1,5 lần người ngắn nhất.
- **Bố cục:** ô người nói chiếm ≥ 45% chiều rộng, không phần tử đồ hoạ nào đè lên vùng video người nói, không chữ nào tràn khung. Biểu đồ vẽ đúng tỉ lệ số liệu.
- Mốc thời gian vượt quá độ dài clip, biểu đồ chồng giờ nhau, ảnh còn thiếu.

Nếu báo **chữ tràn khung**, hãy rút gọn chữ ở trường được nêu tên.

## 5. Lỗi hay gặp

- **`config.json sai cú pháp JSON ở dòng ...`**: thường do thiếu dấu phẩy giữa hai mục, thừa dấu phẩy ở mục cuối, hoặc dùng nháy đơn `'` thay cho nháy kép `"`.
- **`Không tìm thấy 'ffmpeg'`**: chưa cài ffmpeg hoặc chưa mở lại terminal sau khi cài.
- **Clip iPhone màu bị nhạt**: do quay ở chế độ HDR. Tắt HDR khi quay (Cài đặt → Camera → Định dạng / Ghi video HDR), hoặc xuất lại clip ở dạng SDR.
- Thư mục `build/` chỉ là bộ nhớ tạm, xoá được bất cứ lúc nào.
