<p align="center">
  <img src="../../../assets/haskap-oss.png" alt="Haskap logo" width="112">
</p>

<h1 align="center">Haskap</h1>

<p align="center">
  <a href="../../../README.md">English</a> ·
  <a href="../zh-CN/README.md">简体中文</a> ·
  <a href="../es/README.md">Español</a> ·
  <a href="../hi/README.md">हिन्दी</a> ·
  <a href="../pt-BR/README.md">Português (Brasil)</a> ·
  <a href="../fr/README.md">Français</a> ·
  <a href="../ja/README.md">日本語</a> ·
  <a href="../ko/README.md">한국어</a> ·
  <a href="../de/README.md">Deutsch</a> ·
  <a href="../he/README.md">עברית</a> ·
  <a href="../ar/README.md">العربية</a> ·
  <a href="../id/README.md">Bahasa Indonesia</a> ·
  <a href="../ru/README.md">Русский</a> ·
  <a href="../tr/README.md">Türkçe</a> ·
  <b>Tiếng Việt</b> ·
  <a href="../pl/README.md">Polski</a>
</p>

<p align="center">
  Đây là bản dịch của <a href="../../../README.md">bản gốc tiếng Anh</a>; nếu hai bản khác nhau, bản tiếng Anh được ưu tiên.
</p>

<p align="center">
  Các agent và workflow AI mã nguồn mở phổ biến, chạy nguyên bản trên máy Linux hoặc Mac của chính bạn,
  mỗi cái đều nằm trong cùng một bộ kiểm soát: sandbox riêng, hạn mức chi tiêu của bạn, và không giữ lại gì
  cho đến khi bạn duyệt.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alpha.** Haskap chạy trên Linux và macOS. Hãy chuẩn bị tinh thần gặp lỗi và thay đổi.

## Haskap làm gì

- **Một danh mục các dự án mã nguồn mở.** Agent lập trình, công cụ nghiên cứu, trình quét bảo mật,
  các bộ skill và nhiều thứ khác, mỗi cái được ghim vào một phiên bản và chạy đúng như tác giả đã làm ra
  ([Các mục trong danh mục](../../guides/entries.md)).
- **Một cuộc trò chuyện.** Mô tả điều bạn muốn. Haskap hỏi những gì nó cần, đề xuất một kế hoạch
  dùng những gì đã cài, và chạy khi bạn bấm Bắt đầu chạy.
- **Cùng một bộ kiểm soát cho mọi mục.** Mỗi lượt chạy đều nằm trong sandbox, dùng các kết nối của bạn,
  không vượt hạn mức chi tiêu của bạn, có lệnh rủi ro được kiểm tra, và có những gì nó tạo ra được
  kiểm tra. Bạn duyệt kết quả trước khi bất cứ thứ gì được giữ lại ([Bảo mật](security.md)).
- **Agent và workflow của riêng bạn.** Nhờ Haskap tạo một agent cho việc bạn hay làm,
  rồi @mention nó trong bất kỳ cuộc trò chuyện nào hoặc dùng nó làm một bước trong workflow
  ([Agent](../../guides/agents.md), [Workflow](../../guides/workflows.md)).
- **Model của bạn.** Kết nối gói Claude, ChatGPT, Kimi hoặc GLM, GitHub Copilot (thử nghiệm), OpenRouter, khóa
  API, hoặc máy chủ model cục bộ như Ollama hay llama.cpp trong Cài đặt, Model ([Nhà cung cấp
  model](../../models/providers.md)).
- **Nơi chạy.** Chạy một bước trên máy tính này, trên một máy ảo Linux trong nó, hoặc trên máy tính hay máy
  chủ khác mà bạn thêm trong Cài đặt, Máy, với cùng các kiểm soát ở mọi nơi ([Máy](../../guides/machines.md)).
- **Nhóm.** Chia sẻ một cuộc trò chuyện với những người bạn tin tưởng, mỗi người dùng Haskap của riêng mình;
  Haskap của người chủ trì giữ kế hoạch và chạy nó ([Nhóm](../../guides/crews.md)).
- **Từ các thiết bị khác của bạn.** Mở Haskap từ điện thoại hoặc máy tính khác, ở nhà hoặc qua VPN như
  Tailscale; công việc vẫn tiếp tục chạy trên máy tính này ([Truy cập từ xa](../../install/remote.md)).
- **Trợ giúp ở mọi trang.** Nút **?** trả lời các câu hỏi về Haskap dựa trên chính tài liệu của Haskap ([Trợ
  lý trợ giúp](../../guides/help-assistant.md)). Các trang của Haskap có 16 ngôn ngữ.

## Cài đặt

Trên Linux, bạn cần x86-64 với kernel 6.12 trở lên. ARM64 chạy được từ mã nguồn nhưng chưa
được kiểm chứng toàn bộ. Với ứng dụng Mac, xem [macOS](../../install/macos.md). Hỗ trợ Windows gốc
đang ở mức thử nghiệm và phải tự bật; xem [Windows](../../install/windows.md).

### Ứng dụng desktop (.deb)

Tải tệp `.deb` từ [Releases](https://github.com/haskap-oss/haskap/releases), rồi:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

Mở **Haskap OSS** từ menu ứng dụng. Ở lần khởi động đầu, nó kiểm tra máy tính này và
hỏi bạn muốn cài kích thước nào (**Light**, **Medium** hoặc **Full**); không có gì được cài cho đến khi bạn
chọn. Sau đó nó nhờ bạn thiết lập chủ sở hữu. Để gỡ: `sudo apt remove haskap-desktop`.

### Ứng dụng Mac

Ứng dụng Mac chạy gốc, không cần máy ảo. Tải về từ
[Releases](https://github.com/haskap-oss/haskap/releases), rồi đọc [macOS](../../install/macos.md)
để biết về lần mở đầu tiên, những gì chạy được trên Mac và cách các lượt chạy bị giới hạn.

### Từ mã nguồn

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` cài những gì còn thiếu, kiểm tra mọi bản tải xuống với mã băm đã ghim, và
mở Haskap trong trình duyệt của bạn. Chạy lại bất cứ lúc nào để tiếp tục hoặc sửa một
bản cài. `./setup.sh --required-only` bỏ qua các mục trong danh mục, và
`./setup.sh check` cho biết những gì đã cài. Chi tiết: [Bắt đầu](../../install/getting-started.md).

## Lần khởi động đầu

1. Trở thành chủ sở hữu: địa chỉ Gmail của bạn, mật khẩu Haskap, mật khẩu ứng dụng Gmail, rồi
   mã Haskap gửi qua email cho bạn ([Đăng nhập](../../install/access.md)).
2. Kết nối một model trong **Cài đặt, Model**.
3. Mô tả điều bạn muốn trong một cuộc trò chuyện mới.

## Tài liệu

- [Bắt đầu](../../install/getting-started.md)
- [Các mục trong danh mục](../../guides/entries.md)
- [Agent](../../guides/agents.md) và [workflow](../../guides/workflows.md)
- [Máy](../../guides/machines.md) và [nhóm](../../guides/crews.md)
- [Truy cập từ xa](../../install/remote.md)
- [Nhà cung cấp model](../../models/providers.md) và [quy định về nhà cung cấp](../../models/providers-policy.md)
- [Tính phí và giới hạn](../../models/billing-and-limits.md)
- [Bảo mật](security.md)
- [macOS](../../install/macos.md)
- [Windows (thử nghiệm)](../../install/windows.md)
- [Khắc phục sự cố](../../install/troubleshooting.md)
- [Toàn bộ tài liệu](../../README.md)

## Tự do và không tự do

Haskap, cùng mọi thứ trong repository này nằm ngoài `nonfree_upstream/`, đều là mã nguồn mở.
Những mục có giấy phép không tự do (chẳng hạn chỉ cho mục đích phi thương mại) nằm trong
`nonfree_upstream/` theo giấy phép riêng của chúng, và Haskap sẽ hỏi trước khi một kế hoạch dùng đến.
Không phần nào của Haskap cần đến chúng. Xem [Mục tự do và không tự do](../../guides/entries.md#free-and-non-free-entries)
và [Tuân thủ](../../../COMPLIANCE.md).

Giấy phép: Apache-2.0 ([LICENSE](../../../LICENSE)). [Thông báo bên thứ ba](../../../THIRD_PARTY_NOTICES.md).
