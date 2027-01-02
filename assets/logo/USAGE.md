# Logo DataForge

Mark là ba thanh thu dần, lấy nguyên từ mockup gốc: bronze (rộng nhất, đậm nhất)
→ silver → mart. Wordmark là Bodoni Moda weight 500, optical size 72, đã chuyển
thành path nên file SVG không phụ thuộc font nào.

## File nào dùng ở đâu

| File | Dùng cho |
|---|---|
| `social-preview-1280x640.png` | Settings → General → Social preview |
| `avatar-512.png` | Avatar tổ chức hoặc tài khoản (nền cream) |
| `avatar-dark-512.png` | Bản cho nền tối, nếu cần |
| `logo-lockup-light.svg` | Header README, nền sáng |
| `logo-lockup-dark.svg` | Header README, nền tối |
| `logo-mark.svg` | Mark đơn, nền sáng |
| `logo-mark-dark.svg` | Mark đơn, nền tối |
| `logo-mark-on-cream.svg` | Mark có nền cream sẵn |
| `icon-256.png`, `favicon-32.png` | Favicon cho docs |
| `logo-mark-transparent-512.png` | Mark PNG nền trong, nền sáng |
| `logo-mark-dark-512.png` | Mark PNG nền trong, nền tối |

## Đặt vào repo

    assets/brand/

## Header README tự đổi theo light và dark

```html
<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/logo-lockup-dark.svg">
    <img alt="DataForge" src="assets/brand/logo-lockup-light.svg" width="340">
  </picture>
</p>
```

GitHub có hỗ trợ `<picture>` với `prefers-color-scheme` trong README.

## Màu

| Vai trò | Hex |
|---|---|
| Thanh 1, chữ trên nền sáng | `#111111` |
| Thanh 1, chữ trên nền tối | `#EDE6DC` |
| Thanh 2 | `#77716B` |
| Thanh 3 | `#E6D1BB` |
| Nền cream | `#FAF7F2` |
| Nền tối | `#16130F` |

## Giới hạn

Bodoni Moda là display serif tương phản cao. Wordmark chỉ nên dùng từ khoảng
24px trở lên; dưới mức đó nét mảnh sẽ đứt. Ở cỡ nhỏ (favicon, avatar trong danh
sách repo) dùng mark đơn, không dùng lockup.
