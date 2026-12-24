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
  Một nhà máy phần mềm mã nguồn mở: những dự án AI mã nguồn mở tốt nhất, mỗi dự án đảm nhận phần
  việc nó làm tốt nhất, được nối thành một pipeline từ ý tưởng của bạn đến một pull request đã
  merge. Chạy nguyên bản trên máy tính của chính bạn, mỗi cái đều nằm trong cùng một bộ kiểm soát:
  sandbox, hạn mức chi tiêu của bạn, và không giữ lại gì cho đến khi bạn duyệt.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alpha.** Haskap chạy trên Linux và macOS. Hãy chuẩn bị tinh thần gặp lỗi và thay đổi.

## Haskap làm gì

Làm phần mềm tốt cần nhiều bước: định hình ý tưởng, lên kế hoạch, viết code, kiểm thử, quét tìm vấn
đề bảo mật, review và phát hành. Các công cụ tất cả trong một làm tốt vài bước trong số đó, còn lại
chỉ làm qua loa. Haskap giao mỗi bước cho một dự án mã nguồn mở được làm ra đúng cho bước đó, đã
được nhiều người dùng và kiểm chứng, rồi nối chúng thành một pipeline mà bạn chạy từ một cuộc trò
chuyện.

- **Bàn bạc trước khi chạy bất cứ thứ gì.** Mở một cuộc trò chuyện và @mention các agent để thử
  thách ý tưởng trước: Critic, **Red team**, **Assumption auditor**, **Novelty analyst** và
  Reviewer, hoặc các agent bạn tự tạo. Không có gì bắt đầu cho đến khi bạn lên tiếng
  ([Agent](../../guides/agents.md)).
- **Kế hoạch dựng từ danh mục.** Mô tả điều bạn muốn. Haskap hỏi những gì nó cần và đề xuất một
  workflow từ 115 mục trong danh mục: agent lập trình (OpenCode, Codex, OpenHands, Aider và nhiều
  agent khác), trình quét bảo mật (Trivy, Gitleaks, OSV-Scanner, Opengrep), công cụ nghiên cứu, tài
  liệu và đa phương tiện, cùng các bộ skill. Mỗi mục được ghim vào một phiên bản và chạy đúng như
  tác giả đã làm ra ([Các mục trong danh mục](../../guides/entries.md)).
- **Từ ý tưởng đến pull request đã merge.** Một lượt chạy tạo ra thay đổi, chạy test, kiểm tra nó và
  nhờ một model thuộc họ khác review. Bạn duyệt, Haskap mở pull request và theo dõi các check và
  review của nó cho đến khi bạn merge. Khi một check thất bại, Haskap đưa ra **Sửa**
  ([Workflow](../../guides/workflows.md)).
- **Cùng một bộ kiểm soát cho mọi công cụ.** Mỗi mục chạy trong sandbox riêng, trên các kết nối của
  bạn, trong một hạn mức chi tiêu duy nhất, có lệnh rủi ro được kiểm tra và những gì nó tạo ra được
  kiểm tra. Không giữ lại gì cho đến khi bạn duyệt ([Bảo mật](security.md)).
- **Agent và workflow của riêng bạn.** Nhờ Haskap tạo một agent cho việc bạn hay làm, hoặc lưu một
  workflow bạn thích. @mention các agent của bạn trong bất kỳ cuộc trò chuyện nào, dùng chúng làm
  các bước, và xuất hoặc nhập agent và workflow để chia sẻ.
- **Model của bạn, máy của bạn.** Dùng gói Claude, ChatGPT, GitHub Copilot, Kimi hoặc GLM, một khóa
  API, OpenRouter, hoặc một model cục bộ ([Nhà cung cấp model](../../models/providers.md)). Chạy
  trên máy tính này, trên một VM trong máy đó, hoặc trên một máy khác bạn thêm vào
  ([Máy](../../guides/machines.md)).
- **Ai cũng có thể thêm một dự án.** Danh mục lớn lên qua pull request: một dự án mã nguồn mở được
  thêm vào thành một mục sẽ có ngay sandbox, các giới hạn, kết nối model và workflow ([Đóng
  góp](CONTRIBUTING.md)).

## Cài đặt

Trên Linux, bạn cần x86-64 với kernel 6.12 trở lên. ARM64 chạy được từ mã nguồn nhưng chưa
được kiểm chứng toàn bộ. Với ứng dụng Mac, xem [macOS](../../install/macos.md). Hỗ trợ Windows gốc
đang ở mức thử nghiệm, không cần Docker, WSL hay máy ảo; xem [Windows](../../install/windows.md).

### Ứng dụng desktop (.deb)

Tải tệp `.deb` từ [Releases](https://github.com/haskap-oss/haskap/releases), rồi:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

Hoặc tự build gói từ một bản sao mã nguồn bằng `make deb`; xem [Build các gói](../../install/desktop-app.md#build-the-packages).

Mở **Haskap OSS** từ menu ứng dụng. Ở lần khởi động đầu, nó kiểm tra máy tính này và
hỏi bạn muốn cài kích thước nào (**Light**, **Medium** hoặc **Full**); không có gì được cài cho đến khi bạn
chọn. Sau đó nó mở Haskap. Để gỡ: `sudo apt remove haskap-desktop`.

[Kích thước cài đặt](../../install/sizes.md) liệt kê các mục trong mỗi kích thước và dung lượng ổ đĩa mỗi kích thước chiếm.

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
`./setup.sh status` cho biết những gì đã cài. Chi tiết: [Bắt đầu](../../install/getting-started.md).

## Lần khởi động đầu

1. Nhấn **Bắt đầu trên máy tính này**: không cần tài khoản. Để mở Haskap từ thiết bị khác, sau này hãy thêm
   đăng nhập trong **Cài đặt, Truy cập & thiết bị** ([Truy cập](../../install/access.md)).
2. Kết nối một model trong **Cài đặt, Model**.
3. Mô tả điều bạn muốn trong một cuộc trò chuyện mới.

## Chế độ phê duyệt

Haskap kiểm tra những gì một lượt chạy tạo ra trước khi giữ lại bất cứ thứ gì. Chế độ phê duyệt quyết định Haskap tự làm được bao nhiêu mà không hỏi bạn. Chọn nó từ chip cạnh nút gửi; mặc định là **Hỏi**.

| | **Hỏi** | **Kiểm tra đạt** | **Tự động hoàn toàn** |
|---|---|---|---|
| Giữ lại những gì lượt chạy tạo ra | hỏi bạn | giữ lại nếu mọi kiểm tra đều đạt, nếu không thì hỏi | giữ lại và cho bạn biết các kiểm tra tìm thấy gì |
| Thay đổi kế hoạch của một lượt chạy khi nó đang chạy | hỏi bạn | hỏi bạn | thay đổi và nói rõ trong cuộc trò chuyện |
| Nâng hạn mức chi tiêu của lượt chạy hoặc số lần kế hoạch được đổi | hỏi bạn | hỏi bạn | nâng lên khi phần còn lại đáng làm, và nói rõ |
| Push lên GitHub | hỏi bạn | hỏi bạn | hỏi bạn |
| Hành động có rủi ro **Rất cao**: hành động đăng bài, thanh toán hoặc không thể hoàn tác | hỏi bạn | hỏi bạn | hỏi bạn |

Ở mọi chế độ, mục tiêu và các kiểm tra ở cuối vẫn giữ nguyên, và hạn mức chi tiêu hằng ngày của bạn cho khóa API vẫn áp dụng. Chế độ mới áp dụng cho mọi lượt chạy có kiểm tra kết thúc từ lúc đó ([Haskap điều khiển một lượt chạy thế nào](../../guides/workflows.md#haskap-drives-the-run)).

## Tài liệu

- [Bắt đầu](../../install/getting-started.md)
- [Các mục trong danh mục](../../guides/entries.md)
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
và [Tuân thủ](../../reference/compliance.md).

Giấy phép: Apache-2.0 ([LICENSE](../../../LICENSE)). [Thông báo bên thứ ba](../../../THIRD_PARTY_NOTICES.md).

## Đóng góp

Bạn muốn giúp sức? Hãy đọc [Đóng góp cho Haskap](CONTRIBUTING.md) trước: tài liệu này cho biết Haskap là gì và các quy tắc mà mọi thay đổi đều tuân theo.
