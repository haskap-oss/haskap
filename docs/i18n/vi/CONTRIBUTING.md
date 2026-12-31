<h1 align="center">Đóng góp cho Haskap</h1>

<p align="center">
  <a href="../../../.github/CONTRIBUTING.md">English</a> ·
  <a href="../zh-CN/CONTRIBUTING.md">简体中文</a> ·
  <a href="../es/CONTRIBUTING.md">Español</a> ·
  <a href="../hi/CONTRIBUTING.md">हिन्दी</a> ·
  <a href="../pt-BR/CONTRIBUTING.md">Português (Brasil)</a> ·
  <a href="../fr/CONTRIBUTING.md">Français</a> ·
  <a href="../ja/CONTRIBUTING.md">日本語</a> ·
  <a href="../ko/CONTRIBUTING.md">한국어</a> ·
  <a href="../de/CONTRIBUTING.md">Deutsch</a> ·
  <a href="../he/CONTRIBUTING.md">עברית</a> ·
  <a href="../ar/CONTRIBUTING.md">العربية</a> ·
  <a href="../id/CONTRIBUTING.md">Bahasa Indonesia</a> ·
  <a href="../ru/CONTRIBUTING.md">Русский</a> ·
  <a href="../tr/CONTRIBUTING.md">Türkçe</a> ·
  <b>Tiếng Việt</b> ·
  <a href="../pl/CONTRIBUTING.md">Polski</a>
</p>

<p align="center">
  Đây là bản dịch của <a href="../../../.github/CONTRIBUTING.md">bản gốc tiếng Anh</a>; nếu hai bản khác nhau, bản tiếng Anh được ưu tiên.
</p>

Cảm ơn bạn đã ghé qua. Haskap vẫn còn ở giai đoạn đầu, và mọi sự giúp đỡ, lớn hay nhỏ, đều tạo ra
khác biệt thật sự: một báo cáo lỗi, một bản sửa, một bản dịch, công sức cho phiên bản Mac hoặc
Windows, một mục mới trong danh mục, hay một tính năng bạn mong nó có. Trang này giải thích Haskap
muốn trở thành gì, cách chạy nó, và những gì chúng tôi xem xét trong một pull request.

## Chúng tôi đang xây dựng gì

Làm phần mềm cần rất nhiều bước: định hình ý tưởng, lên kế hoạch, viết code, kiểm thử, kiểm tra bảo
mật, review và phát hành. Có rất nhiều dự án mã nguồn mở làm cực tốt một trong những bước đó.
Haskap ghép chúng lại với nhau. Mỗi bước được giao cho dự án giỏi nhất ở bước đó, các dự án được nối
thành một pipeline, và toàn bộ chạy từ một cuộc trò chuyện, trên model của chính bạn và máy của
chính bạn.

Haskap không cố thay thế các dự án đó hay làm lại những gì chúng làm. Nó là lớp bao quanh chúng:
sandbox, hạn mức chi tiêu, kết nối model, workflow và bước duyệt ở cuối. Khi một công việc cần một
loại công cụ mới, câu trả lời thường là một mục mới trong danh mục, chứ không phải code mới bên trong
Haskap tự làm việc đó.

## Lời hứa mà mọi thứ khác đều dựa vào

Mỗi dự án trong danh mục phải chạy đúng như khi không có Haskap: mọi tính năng, mọi chế độ và mọi
agent được hỗ trợ, trên mọi kết nối model và ở mọi nơi nó có thể chạy. Nếu một việc mà dự án
upstream làm được lại không chạy trong Haskap, đó là lỗi ở adapter của nó. Hãy sửa hoặc báo lỗi,
đừng ghi nó lại như một giới hạn. Trước khi làm một mục, hãy đọc kỹ dự án upstream (README, tài
liệu, cấu hình và các tùy chọn dòng lệnh của nó), để bạn biết mọi thứ nó được thiết kế để làm. Nếu
một tính năng cần thứ gì đó mà người dùng phải tự cung cấp, như tài khoản của chính họ hay việc chấp
nhận một giấy phép, Haskap sẽ hỏi họ. Tính năng đó không bị bỏ đi.

Từ đó có vài quy tắc:

- Code upstream không bao giờ bị sửa. Mỗi mục chạy mã nguồn upstream tại một commit được ghim, được
  kiểm tra bằng hash của nó. Haskap thay đổi những gì bao quanh một dự án, không phải bản thân dự
  án.
- Mọi thứ đều được ghim và không có gì tự cập nhật. Một bản phát hành upstream mới hơn đến dưới dạng
  một bản ghim mới, với adapter được kiểm tra lại và các test được chạy lại.
- Khóa và tài khoản chỉ đến từ chính người dùng, qua hệ thống tài khoản của Haskap. Đừng bao giờ
  gắn sẵn khóa dùng thử hay thông tin đăng nhập mặc định của một dự án upstream.
- Mọi mục đều có cùng một bộ kiểm soát: sandbox, giới hạn chi tiêu và số yêu cầu, bước kiểm tra lệnh
  rủi ro, các bước kiểm tra những gì nó tạo ra, và bước duyệt. Các adapter chỉ khác nhau ở cách áp
  dụng chúng.
- An toàn do hệ thống bảo đảm, không dựa vào lòng tin. Nếu không dựng được sandbox hay một bước kiểm
  tra, lượt chạy sẽ không bắt đầu, và không có gì lặng lẽ lùi về một phương án yếu hơn. Haskap không
  bao giờ cần quyền quản trị cho việc của chính nó.

Chúng tôi cũng rất quan tâm đến cảm giác khi dùng nó. Ai cũng phải nói được điều mình muốn, chọn từ
những lựa chọn đơn giản và hiểu chuyện gì đang diễn ra, mà không cần đọc file cấu hình hay mở
terminal.

## Thiết lập

Bạn cần Linux trên x86-64 với kernel 6.12 trở lên. macOS cũng chạy được, nhưng phần lớn việc phát
triển diễn ra ở phía Linux.

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` cài những gì còn thiếu và kiểm tra mọi bản tải xuống với hash đã ghim của nó. Bạn có thể
chạy lại bất cứ lúc nào để tiếp tục hoặc sửa một bản cài đặt. Nó cũng build các phần
của Haskap viết bằng Rust (`harness/platform/`), bằng Rust của bạn, hoặc bằng một bản đã ghim mà nó tải về khi
máy bạn không có Rust hay Rust quá cũ. Sau khi sửa phần Rust đó, hãy chạy lại nó.

Để thử giao diện mà không cần khóa nào, hãy chạy `make demo-empty`. Lệnh này khởi động ứng dụng
thật với các agent chạy theo kịch bản và các bản thay thế cục bộ, nên không có gì gọi model hay rời
khỏi máy tính của bạn.

Test chạy qua `scripts/run_tests.py`. Hãy chạy các test cho phần bạn đã thay đổi, ví dụ:

```bash
.venv/bin/python scripts/run_tests.py -n 4 tests/ui/test_projects_ui.py
```

Toàn bộ bộ test phải pass trước khi bất cứ thứ gì được merge. Bộ test này lớn, nên bạn không cần
chạy hết trong lúc làm.

## Cách giúp đỡ

**Lỗi.** Mở một issue bằng biểu mẫu báo lỗi. Hãy nói bạn đã làm gì, bạn mong đợi gì và chuyện gì đã
xảy ra, kèm hệ điều hành và cách bạn cài Haskap. Các bản sửa rất được hoan nghênh, và những bản sửa
nhỏ là cách hay để làm quen với code.

**Mac và Windows.** Linux đi trước, rồi đến macOS, rồi Windows, và mỗi nền tảng phải đạt cùng một
lời hứa trước khi chúng tôi coi là xong. Nếu bạn dùng Mac hoặc PC Windows, kiểm thử và sửa lỗi ở đó
là một trong những việc hữu ích nhất lúc này. [TO-DO.md](../../../TO-DO.md) có các mục còn
mở.

**Bản dịch.** Ứng dụng có sẵn bằng 15 ngôn ngữ, và mọi đoạn chữ trong đó đều được dịch sang tất cả,
trong `harness/ui/words/<code>.json` (một số chuỗi còn có phiên bản cho Mac). Nếu bạn sửa hoặc thêm
chữ trong ứng dụng, phần đó cũng cần được dịch. Người bản ngữ kiểm tra lại các bản dịch hiện có sẽ
giúp ích rất nhiều. Tài liệu vẫn giữ bằng tiếng Anh, trừ README, trang bảo mật và hướng dẫn này,
được dịch trong `docs/i18n/`. Thay đổi ở bất kỳ trang nào trong số đó cũng cần được làm y như vậy ở
cả 15 bản dịch.

**Các mục trong danh mục.** Mỗi mục là một dự án upstream được ghim trong `catalog_upstream/<id>/`
cộng với một adapter trong `adapters/<id>_adapter/`.
[Một mục được xây dựng thế nào](../../guides/entries.md#how-an-entry-is-built) đi qua từng phần. Hãy
xem một adapter có sẵn cho loại dự án tương tự trước khi bắt đầu một adapter mới. Một mục mới nằm trong bản cài Full; đội ngũ Haskap xem xét mục nào xứng đáng có chỗ trong Light hoặc Medium ([Kích thước cài đặt](../../install/sizes.md)).

**Tính năng.** Với bất cứ thứ gì lớn hơn một bản sửa, hãy mở issue trước, để chúng ta bàn xem nó
hợp thế nào trước khi bạn bỏ thời gian vào.

Một tính năng mới của chính Haskap ra mắt như một trong các [Thử nghiệm](../../guides/experiments.md): bị ẩn, các route của nó bị từ chối, cho đến khi người dùng cài đặt Thử nghiệm, và nó chỉ rời khỏi đó khi nhóm Haskap quyết định nó đã sẵn sàng. Một mục catalog mới hoặc được cập nhật, và một bản sửa, không đi vào đó. [AGENTS.md](../../../AGENTS.md) hướng dẫn cách làm, cho bạn và agent lập trình của bạn.

## Một dự án vào danh mục như thế nào

Thêm một dự án mã nguồn mở, hay chuyển nó lên một bản phát hành mới hơn, đều đi qua cùng các bước:

1. **Đọc hết.** README, tài liệu, cấu hình, các tùy chọn dòng lệnh, plugin, connector và các phần
   bổ sung tùy chọn của nó, để bạn biết mọi thứ nó làm được.
2. **Kiểm tra giấy phép.** Một giấy phép tự do thì vào danh mục chính. Một giấy phép không tự do
   nhưng vẫn cho phép phân phối lại thì vào khu vực non-free, như Debian vẫn làm. Những điều khoản
   cấm phân phối lại, hoặc cấm dùng chung với các công cụ khác, khiến nó không được đưa vào.
3. **Ghim nó, không sửa đổi.** Nhập nó tại một commit được ghim bằng `scripts/upstream_import.py`
   (một tag phát hành nếu có). Chỉ bản ghi của nó, kèm hash của cây, được commit. Mọi thứ nó cài
   cũng được ghim bằng hash, với tính năng tự cập nhật và telemetry bị tắt.
4. **Làm cho mọi tính năng chạy được.** Cài những gì mỗi tính năng cần. Mỗi dịch vụ nó có thể dùng
   (đăng nhập GitHub, Sentry, Notion, một nhà cung cấp hình ảnh hay giọng nói) có một tài khoản
   trong `adapters/<id>_adapter/accounts.yaml`, được liệt kê dưới `accounts:` của manifest kèm mục đích
   dùng. Người dùng kết nối nó một lần trong phần Thiết lập của mục, và các lượt chạy dùng nó từ đó
   về sau. Các connector được host sẵn được khai báo trong `pack.remote_mcp`, với OAuth trong trình
   duyệt của người dùng nếu dịch vụ dùng OAuth. Hermes Agent và Knowledge Work Data là những ví dụ
   tốt. Đừng bao giờ đánh dấu một tính năng là không khả dụng chỉ vì nó cần tài khoản. Chỉ một trở
   ngại thật sự, như điều khoản của nhà cung cấp cấm việc đó, mới trở thành một thông báo trong
   danh mục, kèm lý do.
5. **Áp các bộ kiểm soát của Haskap.** Nó chạy trong sandbox với cùng các giới hạn, bước kiểm tra
   lệnh, bước kiểm tra kết quả và bước duyệt như mọi mục khác. Ở chỗ nào Haskap tự làm một việc
   (mở pull request sau khi bạn duyệt, bản phát hành mới hơn dưới dạng một bản ghim mới), thì việc
   đó thay cho cách làm riêng của mục.
6. **Làm cho nó dễ tìm.** Thêm dòng của nó vào hướng dẫn danh mục, các skill và các dòng
   "People ask for this when" (người ta yêu cầu điều này khi) của nó vào phần tìm công cụ
   (`scripts/tool_search_skills.py`, `scripts/tool_search_lines.py`), số sao, kích thước và thông
   báo bên thứ ba của nó, cùng các đoạn chữ trong danh mục của nó ở cả 15 ngôn ngữ.
7. **Kiểm thử nó.** Thêm các test offline cho nó, và chạy thật (`scripts/live_entry.py`) ở chỗ nó
   dùng model, ghi lại trong manifest của nó số yêu cầu mà việc đó tốn.

[Đầy đủ chức năng](../../guides/entries.md#full-functionality)
và [Một mục được xây dựng thế nào](../../guides/entries.md#how-an-entry-is-built)
đi sâu vào từng phần.

## Viết thay đổi

- Thêm hoặc cập nhật test cho những gì bạn thay đổi.
- Nếu thay đổi của bạn để lại code không còn gì dùng đến, hãy xóa nó. "Không dùng" nghĩa là không
  có thứ gì người dùng chạm tới được hôm nay (ứng dụng, dòng lệnh, một workflow có sẵn, một lệnh mà
  agent chạy) cuối cùng gọi đến nó.
- Haskap chưa có bản phát hành ổn định, nên không có code chuyển đổi hay tương thích cho dữ liệu chỉ
  tồn tại trong quá trình phát triển. Hãy thay đổi định dạng trực tiếp.
- Mỗi file bắt đầu bằng một comment đầu file ngắn (đường dẫn của nó, nó dùng để làm gì và cái gì dùng
  nó), và mỗi hàm có một comment phía trên. Hãy theo phong cách của các file xung quanh.
- Một phần backend của Haskap là thư viện Rust `harness/platform/shared/native/`. Nó không có bản sao Python:
  phần còn lại của Haskap và mọi adapter import module Python đứng trước nó (ví dụ
  `harness/entries/kinds.py`). Adapter được viết bằng Python.
- Các chương trình Rust trong `harness/platform/` là bản sao của code Python vẫn được giữ làm phương án dự
  phòng. Nếu bạn sửa bên này, hãy sửa cả bên kia. Các test so sánh
  (`tests/entries/test_exec_guard_rust.py` và `tests/entries/test_native_helpers.py`) kiểm tra
  rằng chúng vẫn hoạt động giống nhau.
- Trong giao diện, hãy viết cho người đang dùng, bằng lời lẽ đơn giản. Thanh bên có thể nằm ở bên
  nào cũng được, nên mọi thứ nổi ở một góc phải đặt ở phía đối diện với nó. Tiếng Ả Rập và tiếng
  Do Thái đảo ngược bố cục, nên hãy kiểm tra thay đổi của bạn ở một trong hai ngôn ngữ đó nữa.
- Đừng bao giờ commit thông tin đăng nhập hay dữ liệu cá nhân.

## Gửi pull request

Mỗi pull request chỉ chứa một thay đổi. Trong phần mô tả, hãy nói điều gì khác đi với người dùng
Haskap và bạn đã kiểm thử thế nào, kể cả những gì bạn không kiểm thử được, như một hệ điều hành khác
hay một tài khoản bạn không có. Mẫu pull request có một danh sách kiểm tra ngắn dựa trên trang này.

Commit message trong repo này là một câu đơn giản mô tả điều Haskap giờ đây làm được. Hãy xem
`git log` để có ví dụ.

Nếu bạn phát hiện một vấn đề bảo mật, xin đừng đăng nó trong một issue công khai. Thay vào đó, hãy
báo riêng qua security advisories của GitHub cho repository này.

Khi đóng góp, bạn đồng ý rằng công việc của bạn được cấp phép theo Apache-2.0, giống như phần còn lại
của Haskap ([LICENSE](../../../LICENSE)).
