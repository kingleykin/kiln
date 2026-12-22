# Kiln

Kho ứng dụng iOS cá nhân, cài và cập nhật qua SideStore. Mỗi app build trên
GitHub Actions thành file IPA không ký, đưa lên GitHub Releases của repo này, rồi
`source.json` trên GitHub Pages được sinh lại. SideStore ký app bằng Apple ID của
bạn ngay trên iPhone.

Địa chỉ source để thêm vào SideStore:

```text
https://kingleykin.github.io/kiln/source.json
```

## Cấu trúc

| Đường dẫn | Nội dung |
|---|---|
| `apps/<id>.json` | Metadata và lịch sử phiên bản của từng app. Sửa tay mô tả, icon, danh mục. Danh sách `versions` do workflow ghi |
| `source.config.json` | Tên, mô tả, icon của source |
| `public/` | Nội dung đưa lên GitHub Pages. `source.json` là file sinh ra, không sửa tay |
| `scripts/kiln.py` | Đọc IPA, thêm phiên bản, sinh và kiểm tra `source.json` |
| `.github/workflows/build-ios.yml` | Workflow dùng chung để build và phát hành, app nào cũng gọi được |
| `.github/workflows/pages.yml` | Chạy test, kiểm tra `source.json`, đưa `public/` lên Pages |

## Đưa một app mới vào Kiln

1. Tạo `apps/<id>.json` theo mẫu `apps/kreader.json` với `versions: []`, thêm
   icon 512×512 vào `public/icons/`. `bundleIdentifier` phải trùng với app và
   không bao giờ đổi, đổi là SideStore coi như app khác và mất dữ liệu.
2. Trong repo của app, tạo `.github/workflows/release-ios.yml`:

   ```yaml
   name: Release iOS
   on:
     push:
       tags: ["v*"]
     workflow_dispatch:
       inputs:
         publish:
           type: boolean
           default: false
   jobs:
     release:
       uses: kingleykin/kiln/.github/workflows/build-ios.yml@main
       with:
         app-id: myapp
         app-name: MyApp
         framework: flutter        # hoặc swift, kèm xcode-project và xcode-scheme
         working-directory: .
         publish: ${{ github.event_name == 'push' || inputs.publish }}
       secrets: inherit
   ```

3. Thêm secret `KILN_TOKEN` cho repo app (xem mục dưới).

## Tạo KILN_TOKEN

Workflow cần quyền ghi vào repo `kiln` để tạo release và cập nhật source.

1. Mở GitHub, vào Settings, Developer settings, Fine-grained tokens, Generate new token.
2. Repository access: Only select repositories, chọn `kiln`.
3. Permissions: Contents, Read and write. Không cấp gì thêm.
4. Chép token, mở repo app, vào Settings, Secrets and variables, Actions, tạo
   secret tên `KILN_TOKEN`.

Muốn nhận tin nhắn khi phát hành xong thì thêm `TELEGRAM_BOT_TOKEN` và
`TELEGRAM_CHAT_ID`.

## Phát hành một phiên bản

1. Tăng `version` trong app (Flutter: `pubspec.yaml`, ví dụ `1.0.2+3`).
2. Viết mô tả phát hành vào `release_notes/vi/<phiên bản>.txt` trong thư mục của
   app, theo [chuẩn bên dưới](#chuẩn-mô-tả-phát-hành), rồi commit cùng phiên bản.
3. Gắn tag trùng phiên bản:

   ```bash
   git tag -a v1.0.2 -m "MyApp 1.0.2"
   git push origin v1.0.2
   ```

4. Workflow kiểm tra mô tả, build, chạy test, đóng gói IPA, tạo release
   `myapp-v1.0.2` trong repo này, sinh lại `source.json`. Pages cập nhật sau khoảng
   1 phút.
5. Mở SideStore, vào My Apps, bấm Update.

Workflow dừng và không đụng tới source khi: mô tả sai chuẩn, test lỗi, tag khác
phiên bản trong app, phiên bản đã phát hành, hoặc bundle id khác với
`apps/<id>.json`.

App chưa có `release_notes/vi/` thì workflow lấy phần nội dung của tag (từ dòng thứ
ba của lời nhắn tag), cũng phải đúng chuẩn.

## Chuẩn mô tả phát hành

Mỗi phiên bản có một đoạn chữ thuần, dùng nguyên văn cho mọi store: SideStore, App
Store, Google Play và trang GitHub Release.

```text
- Mới: Thêm màn Nghe riêng
- Cải thiện: Mở app nhanh hơn
- Sửa lỗi: Thống kê giảm theo khi xoá truyện
```

`kiln.py check-notes <file>` kiểm tra, `add-version` từ chối mô tả sai chuẩn:

- Tối đa 500 ký tự (giới hạn của Google Play, chặt nhất), 6 dòng, mỗi dòng 100 ký tự.
- Mỗi dòng bắt đầu bằng `- ` và một nhãn, theo thứ tự `Mới`, `Cải thiện`, `Sửa lỗi`,
  `Lưu ý` (tiếng Anh: `New`, `Improved`, `Fixed`, `Note`). SideStore chỉ hiện ba dòng
  đầu trong My Apps, nên trong mỗi nhãn, điều quan trọng nhất đứng trước.
- Không Markdown, HTML, link hay số PR: SideStore vẽ Markdown, store khác hiện nguyên
  ký hiệu.
- Không nhắc tên store hay nền tảng: App Store cấm nêu nền tảng và chợ ứng dụng khác
  (Guideline 2.3.10).

## Phát hành từ máy (không qua CI)

Dùng một file mô tả cho cả hai lệnh, để GitHub Release và SideStore không lệch nhau:

```bash
NOTES=path/to/myapp/release_notes/vi/1.0.0.txt
python3 scripts/kiln.py check-notes "$NOTES"
python3 scripts/kiln.py inspect path/to/MyApp.ipa
gh release create myapp-v1.0.0 path/to/MyApp.ipa --repo kingleykin/kiln --title "MyApp 1.0.0" --notes-file "$NOTES"
python3 scripts/kiln.py add-version --app myapp --ipa path/to/MyApp.ipa \
  --download-url https://github.com/kingleykin/kiln/releases/download/myapp-v1.0.0/MyApp.ipa \
  --notes-file "$NOTES"
python3 scripts/kiln.py generate
git commit -am "release: myapp 1.0.0" && git push
```

## Kiểm tra

```bash
python3 -m unittest discover -s tests
python3 scripts/kiln.py validate
```

## Giới hạn

- Repo này public nên ai biết địa chỉ cũng tải được IPA. Không đưa secret vào app.
  Supabase anon key và `GoogleService-Info.plist` là cấu hình phía client nên chấp
  nhận được.
- Apple ID miễn phí: app hết hạn sau 7 ngày, tối đa 3 app cùng lúc tính cả SideStore.
- SideStore vẫn cần Wi-Fi và LocalDevVPN khi cài hoặc gia hạn.
- Ký bằng Apple ID miễn phí thì Push Notifications không hoạt động.
- Runner macOS trên repo private tính phút gấp 10 lần. Có thể dùng MacBook làm
  self-hosted runner qua input `runs-on`.
