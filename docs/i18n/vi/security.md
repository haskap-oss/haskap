# Mô hình bảo mật

[English](../../reference/security.md) · [简体中文](../zh-CN/security.md) · [Español](../es/security.md) · [हिन्दी](../hi/security.md) · [Português (Brasil)](../pt-BR/security.md) · [Français](../fr/security.md) · [日本語](../ja/security.md) · [한국어](../ko/security.md) · [Deutsch](../de/security.md) · [עברית](../he/security.md) · [العربية](../ar/security.md) · [Bahasa Indonesia](../id/security.md) · [Русский](../ru/security.md) · [Türkçe](../tr/security.md) · **Tiếng Việt** · [Polski](../pl/security.md)

Đây là bản dịch của [bản gốc tiếng Anh](../../reference/security.md); nếu hai bản khác nhau, bản tiếng Anh được ưu tiên.

Trang này nói Haskap thực thi những gì, bằng cách nào, và những gì nó không bảo vệ
được. Code là căn cứ cuối cùng: nếu trang này và code khác nhau, code
đúng. Những gì đã được kiểm chứng, và đến mức nào, nằm trong
[capabilities.md](../../reference/capabilities.md).

## Những gì được thực thi

**Repository của bạn chỉ thay đổi qua các bước bạn duyệt.** Một lượt chạy làm việc trên bản sao
repository của riêng nó, tạo trong thư mục của lượt chạy (`harness/host/cli.py`): một
bản clone trạng thái đã commit, hoặc một bản sao của thư mục không phải Git
repository. Working tree, index và branch đang checkout của bạn không bao giờ bị ghi.
Một thay đổi mã chỉ có thể được duyệt khi các bước kiểm tra của Haskap trên đúng thay đổi đó
đã đạt và không có gì trong bản sao thay đổi kể từ đó (`harness/host/apply.py`). Một
thay đổi đã duyệt trở thành branch `haskap/<run>` trong repository của bạn, chứa
commit đã kiểm tra. Với dự án trên GitHub, **Duyệt** còn push branch đó
và mở một pull request, trừ khi **Khi bạn duyệt, mở một pull request** đang
tắt; **Merge** là một bước riêng. Haskap không bao giờ force-push, không bao giờ dùng
branch mặc định làm head branch, chỉ cập nhật branch có sẵn bằng
fast-forward (một vòng tiếp theo trên cùng pull request), và chỉ merge khi
GitHub báo mọi điều kiện merge đã thỏa, chỉ khi head của pull request
vẫn là commit đã duyệt, và không dùng quyền bỏ qua của quản trị viên
(`harness/host/publish.py`). Ngoại lệ duy nhất cho quy tắc mỗi bước một lần bấm là một yêu cầu thường trực bạn đã đưa ra trong
cuộc trò chuyện, chẳng hạn "merge khi nó xanh": khi đó Haskap merge ngay khi các
điều kiện trên được thỏa (`harness/ui/run_finish.py`). Xem
[Phát hành](../../guides/workflows.md#publishing).

**Chế độ duyệt của bạn không bao giờ duyệt mọi thứ.** Chế độ (**Hỏi**, **Kiểm tra
đạt** hoặc **Tự động hoàn toàn**) quyết định khi nào Haskap hỏi bạn
(`harness/runtime/approval_settings.py`). Dù ở chế độ nào, Haskap vẫn hỏi bạn với
một lượt chạy có các mục có thể tác động ra thế giới thật (mức rủi ro R3), với một thay đổi
chưa được model nào thuộc họ khác review, và với một thay đổi cho dự án có
origin trên GitHub. Phê duyệt không bao giờ thay cho kiểm tra: một thay đổi chưa đạt các bước kiểm tra
thì không thể được áp dụng.

**Bản cài được ghim.** `./setup.sh` kiểm tra uv nó tải xuống với một
sha256 đã ghim, cài các gói Python từ `requirements.lock` với mỗi
gói được kiểm tra theo mã băm của nó, và cài từng runtime (Node, Codex,
Kimi Code CLI, Claude Code, GitHub Copilot CLI) cùng từng mục trong danh mục
chỉ sau khi kiểm tra các digest trong `config/toolchains.yaml`. Google Chrome
lấy từ apt repository của Google, có khóa ký được ghim theo fingerprint.
Setup chỉ dùng sudo cho các gói hệ thống và cho lần thiết lập Incus duy nhất.

**Vì sao mọi chương trình đều được ghim, và không bao giờ tự cập nhật.** Mỗi mục trong danh mục
được ghim vào một commit chính xác của dự án upstream (kiểm tra bằng tree
hash), mỗi phụ thuộc của nó vào một phiên bản và mã băm chính xác (các lockfile của nó),
và mỗi runtime vào các digest của nó. Có ba lý do:

* Thứ chạy chính là thứ đã được kiểm tra. Một bản phát hành bị xâm nhập, một gói
  bị chiếm quyền hay một bản tải xuống bị thay đổi không thể vào máy tính của bạn qua một bản cập nhật,
  vì không có gì được cài nếu mã băm của nó không khớp với bản ghim.
* Các cơ chế kiểm soát của Haskap được viết cho đúng phiên bản đó. Adapter của một mục
  biết các tùy chọn, cấu hình, các host nó kết nối tới, các công cụ nó
  cung cấp và các hook mà qua đó Haskap kiểm tra lệnh của nó. Một bản phát hành
  mới hơn có thể đổi tên một tùy chọn, kết nối tới host mới, thêm công cụ, đổi định dạng
  hook hoặc thêm tính năng tự cập nhật hay telemetry. Khi đó jail, danh sách cho phép và
  các bước kiểm tra của nó sẽ không còn đúng: một số tính năng sẽ ngừng hoạt động, và
  thứ gì đó mới có thể lọt qua mà không bị kiểm tra.
* Nó chạy giống nhau ở mọi nơi. Cùng một mục cài cùng các tệp trên mọi
  máy tính, nên thứ đã được test chính là thứ bạn chạy.

Vì vậy Haskap tắt tính năng tự cập nhật riêng của mọi mục (`typst update` của Typst, trình cập nhật plugin
của Godot AI, bước kiểm tra cập nhật của một script cài đặt), và một bản phát hành upstream
mới hơn đến với bạn dưới dạng một bản ghim mới trong một bản phát hành Haskap: adapter của nó được kiểm tra
với bản đó, các digest được ghi lại và các test được chạy lại. Những gì bản ghim không
bảo vệ được nằm ở [Các hạn chế khác](#các-hạn-chế-khác).

**Mọi agent và mục trong danh mục đều chạy trong jail.** Mỗi mục trong danh mục, mỗi lượt
của một host agent (Claude Code, Codex và các agent khác), mỗi lượt của agent đã lưu
và mỗi agent tách ra từ một mục đều chạy trong jail riêng, được khởi động bởi
entry broker của lượt chạy (`harness/entries/broker.py`, `harness/runtime/jail.py`).
Trên Linux, jail là bubblewrap; trên macOS là một chính sách Seatbelt mặc định từ chối mọi thứ; trên
Windows (thử nghiệm) là một AppContainer trong một job object.
Các agent riêng của Haskap (planner và các khách mời của một cuộc trò chuyện) chạy
client của gói trong một sandbox bubblewrap riêng, chỉ với các công cụ của Haskap.
Nơi nào không tạo được jail, không có gì khởi động. Xem [Sandbox](#sandbox).

**Các mục trong danh mục chạy dưới cùng các cơ chế kiểm soát.** Mỗi mục trong danh mục là một
dự án mã nguồn mở đã ghim, không chỉnh sửa. Broker, chứ không phải lượt chạy, quyết định
jail của nó được đọc và ghi gì: bản cài của mục, thư mục adapter của nó và
các vị trí ghi được của chính lượt chạy. Các yêu cầu model của mục đi qua
model proxy của Haskap với một quyền được cấp sẽ hết hạn nếu không được duy trì và bị thu hồi khi
mục kết thúc, nên các giới hạn chi tiêu và yêu cầu được áp dụng. Lệnh của nó đi qua
bước kiểm tra lệnh rủi ro của Haskap (`harness/entries/risk_service.py`), vốn chặn khi
lỗi (fail closed); một mục không có hook cho việc đó được kiểm tra ở cấp kernel, với từng chương trình nó
khởi động (`harness/runtime/execve_guard.py`; trên Linux, một chương trình Rust nhỏ, `harness/platform/linux/command-check`, làm việc này với vai trò tiến trình cha của jail, không có Python chen vào). Một mục cần kết nối tới host
riêng sẽ nhận đúng những host mà manifest của nó nêu tên, qua một lối ra duy nhất có danh sách cho phép
(`harness/entries/way_out.py`); mọi thứ khác bị từ chối và ghi lại. Một
lần đăng nhập, thanh toán hay mua hàng mà trình duyệt của một mục sắp thực hiện sẽ dừng
mục đó cho đến khi bạn trả lời, bất kể chế độ duyệt
(`harness/entries/browser_approval.py`). Body của yêu cầu được đọc theo đúng
Content-Type của nó, và body không đọc được thì được tính là đăng nhập. Một lần duyệt
áp dụng cho cùng loại hành động tới cùng origin trong 30 giây. Xem
[Những gì mỗi mục nhận được](../../guides/entries.md#what-every-entry-gets).

**Truy cập mạng là một quyền có tên.** Jail không có mạng riêng,
chỉ có một lối ra duy nhất của nó. Mỗi tiến trình mà chính Haskap khởi động trên code nó không
tin tưởng sẽ nhận một quyền mạng, quyết định theo loại tiến trình đó. Xem
[Quyền mạng](#quyền-mạng).

**Khóa của nhà cung cấp và token GitHub không bao giờ đến được agent.** Khóa của nhà cung cấp nằm
trong model proxy, nơi chỉ đưa cho mục một grant token; token GitHub
nằm ở bước phát hành. Có một ngoại lệ về đăng nhập gói: Claude Code trên
gói Claude giữ phiên đăng nhập riêng trong jail của nó. Xem [Thông tin xác thực](#thông-tin-xác-thực).

**Giới hạn chi tiêu và yêu cầu được giữ ở proxy.** Mọi yêu cầu dùng khóa API
đều đi qua model proxy của Haskap (`harness/runtime/proxy.py`), nơi giữ trước
chi phí tệ nhất của yêu cầu so với giới hạn chi tiêu của lượt chạy trước khi gửi và
tính phí theo những gì câu trả lời báo về. Bạn có thể đặt một hạn mức hằng ngày cho mọi thứ gửi bằng các khóa API
của mình (`harness/runtime/key_spend_cap.py`), và mỗi lượt chạy mục có một
giới hạn số yêu cầu model (`harness/runtime/request_limit.py`). Một yêu cầu
sẽ vượt giới hạn thì bị từ chối mà không được gửi. Xem
[billing-and-limits.md](../../models/billing-and-limits.md).

**Một thay đổi mã được kiểm tra trước khi có thể được duyệt.** Bước kiểm tra của lượt chạy
commit thay đổi và đóng băng nó vào một repository do Haskap sở hữu, rồi kiểm tra
commit đã đóng băng đó (`harness/host/checks.py`): bộ test trên các tệp của nó,
bước kiểm tra revert-rồi-chạy-lại để xác nhận các test của nó thất bại khi không có thay đổi, các test mà
tác vụ nêu là thất bại trước và đạt sau, quét bí mật, kiểm tra
phụ thuộc, đường dẫn trong danh sách chặn, đường dẫn được bảo vệ, giới hạn kích thước, độ bao phủ của reviewer và
sự đồng thuận. Ngoài các lượt review dưới đây, các bước kiểm tra không hỏi model nào. Cổng ra quyết định
(`harness/checks/gate.py`) là code thuần, không import SDK model hay HTTP
client nào (`tests/review_gate/test_gate_is_deterministic.py`). Mọi nhánh quyết định
đều chặn khi lỗi: hết thời gian, lỗi hay đầu ra không phân tích được đều là từ chối.

**Review do một họ model khác thực hiện, không biết ai đã tạo thay đổi.** Tối đa hai
reviewer, mỗi người đọc thay đổi trong bản sao làm việc riêng và viết một
kết luận. Reviewer không bao giờ thuộc họ model của bất kỳ model nào đã làm việc trên
thay đổi đó (`harness/review/families.py`). Nó được xem thay đổi với
tên các model và mục đã tạo ra thay đổi bị xóa đi, và không có các
tệp trong danh sách chặn, được nêu tên là đã giữ lại (`harness/review/blind.py`). Nó
không thấy kết luận của reviewer kia. Khi không có model nào thuộc họ khác được
kết nối, thay đổi được đánh dấu là chưa review, và chỉ bạn mới duyệt được.
Các kết quả không phải mã (một tài liệu, một báo cáo) cũng được một model thuộc
họ khác review, và các trích dẫn của báo cáo được tìm trong những nguồn mà chúng
dẫn (`harness/host/graph.py`).

**Mọi lần chặn đều có hiệu lực.** Một lần chặn của reviewer ngăn việc duyệt thay đổi đó,
bất kể bằng chứng của nó ra sao.

**Một lượt chạy giữ nguyên workflow của nó.** Lượt chạy lưu workflow nó chạy, kèm
digest, cùng model, các giới hạn và cài đặt kiểm tra (`host/run.json`); khi tiếp tục,
nó chạy tiếp workflow đã lưu đó, không phải một bản sửa sau này. Mọi vòng lặp trong
workflow đều có giới hạn, và tổng số bước của lượt chạy cũng vậy
(`harness/host/workflow.py`).

**Những gì Haskap hiển thị và ghi nhớ đều được che.** Bản ghi của Haskap về các lần gọi
công cụ của chính nó giữ một bản tóm tắt ngắn đối số của mỗi lần gọi, không bao giờ giữ nội dung
tệp, và các chuỗi trông giống bí mật bị xóa (`harness/haskap_agents/activity.py`).
Ngữ cảnh dự án được xây từ các bản ghi lượt chạy với cùng cách che đó, và không bao giờ
từ log yêu cầu, khóa, quyền được cấp hay nội dung đầu ra
(`harness/context/project_sources.py`). Cả hai đều dùng `harness/record/redaction.py`.

**Tài liệu đính kèm là dữ liệu.** Một tệp PDF, ảnh hay văn bản đính kèm vào
cuộc trò chuyện được đọc bởi một worker bị giới hạn bằng Landlock và seccomp, không có
mạng, chỉ ghi vào thư mục riêng của nó, với giới hạn thời gian và giới hạn
không gian địa chỉ (`harness/documents/attach_worker.py`). Haskap nhận văn bản của nó với nhãn
tài liệu tham khảo, không thể thay đổi hướng dẫn hay quyền của nó.

**Các công cụ tệp riêng của Haskap chỉ đọc và truy vấn.** Mỗi lần gọi `read_document` hoặc
`query_data` là một tiến trình bị giới hạn mới: không có mạng, chỉ đọc
tệp đính kèm của cuộc trò chuyện và không gian làm việc của nó, chỉ ghi vào một thư mục nháp
riêng, với giới hạn về
thời gian CPU, bộ nhớ, thời gian, đầu ra và kích thước tệp (`harness/documents/confined.py`).
Cơ sở dữ liệu SQLite được mở ở chế độ chỉ đọc, và một bộ cấp quyền từ chối mọi
câu lệnh ghi, gắn thêm cơ sở dữ liệu hay nạp extension. Một lệnh trong
không gian làm việc của Haskap phải qua bước kiểm tra lệnh rủi ro trước, rồi chạy trong giới hạn: nó
chỉ ghi vào không gian làm việc, không có mạng và không đọc được dữ liệu,
cài đặt của Haskap hay thư mục home của bạn (`harness/haskap_agents/workspace.py`,
`harness/runtime/confined_driver.py`).

**Agent và workflow đã lưu không được nhiều hơn loại có sẵn.** Lượt của một agent
đã lưu là lượt của host agent trong cùng jail, với cùng các cơ chế kiểm soát. Các
khả năng của nó, đọc từ một danh sách đóng và không bao giờ từ văn bản, chỉ thu hẹp công cụ
của host agent, và các giới hạn của nó chỉ có thể hạ giới hạn của một bước, không bao giờ nâng lên
(`harness/host/saved_agents.py`). Không có **Sửa tệp**, nó làm việc trên bản sao
riêng, không phải bản của lượt chạy. Agent được nhập không bao giờ mang theo ngữ cảnh dự án hay quyền
truy cập web (`harness/catalog/custom.py`). Workflow đã lưu là một danh sách các bước: nó
không mang theo quyền hạn nào, và một thay đổi mã từ nó vẫn chỉ đến được
repository của bạn qua các bước kiểm tra của Haskap và một lần duyệt. Một lần nhập được kiểm tra
trước và không ghi gì cho đến khi bạn chọn **Nhập**. Xem
[Agent tùy chỉnh](../../guides/agents.md#custom-agents) và
[Workflow tùy chỉnh](../../guides/workflows.md#custom-workflows).

**Mọi yêu cầu đều cần phiên của chủ sở hữu.** Mọi route ngoại trừ các bước đăng nhập
đều cần phiên của chủ sở hữu, dù trên máy thực thi, qua đường hầm SSH
hay qua HTTPS gateway. Một phiên cần mật khẩu của chủ sở hữu
và một mã gửi qua email tới địa chỉ của chủ sở hữu. Xem
[access.md](../../install/access.md#signing-in).

**Gateway chỉ cho vào các thiết bị có chứng chỉ.** HTTPS gateway yêu cầu
mọi trình duyệt cung cấp chứng chỉ thiết bị trong lúc bắt tay TLS và chỉ chấp nhận
chứng chỉ do cơ quan cấp chứng chỉ riêng của Haskap ký và vẫn còn trong danh sách
của Haskap. Không có chứng chỉ, quá trình bắt tay thất bại và không phần nào của Haskap trả lời, kể cả
trang đăng nhập; bước đăng nhập vẫn áp dụng thêm ở trên. Khóa riêng của cơ quan cấp chứng chỉ
nằm trong thư mục cài đặt của Haskap (mode 0600), bị ẩn khỏi mọi agent. Khóa của
một thiết bị được đưa một lần vào tệp `.p12` có mật khẩu bảo vệ và không được giữ lại.
Thu hồi một chứng chỉ có hiệu lực ngay: Haskap từ chối nó ở
yêu cầu tiếp theo, và gateway được khởi động lại với danh sách mới. Xem
[remote.md](../../install/remote.md#device-certificates).

## Sandbox

### Jail

Trên Linux, jail là một sandbox bubblewrap do `harness/runtime/jail.py` dựng và
được `confine_check.jailed` kiểm tra trước khi khởi động:

* **Namespace riêng.** Nó chết cùng tiến trình cha và có session cùng các namespace PID,
  IPC và UTS riêng, với `/proc`, `/dev`, `/tmp` và
  `/run` mới, nên không tiến trình nào của host (UI server, supervisor của lượt chạy) hiện ra trong
  `/proc`.
* **Chỉ những vị trí hệ thống nó cần, ở chế độ chỉ đọc**
  (`harness/runtime/host_view.py`): `/usr` cùng các liên kết bên cạnh và các mục `/etc`
  mà công cụ của nó đọc, mỗi mục được liệt kê kèm lý do. Trong jail của một mục,
  `/etc/passwd` và `/etc/group` chỉ nêu tên root, bạn và nobody. Không có gì dưới `/opt`, `/srv`,
  `/mnt`, `/media`, `/var` hay thư mục home của người khác được hiển thị.
* **Các thư mục chứa thông tin xác thực bị ẩn toàn bộ.** Ở bất cứ đâu chế độ xem sẽ
  hiện chúng, `/root`, `/home`, `/run`, `/etc/ssl/private`, các thư mục khóa
  riêng dưới `/etc/pki`, `/etc/ssh` cùng các thư mục container, cluster và
  thông tin xác thực dưới `/etc` và `/var/lib` đều là thư mục rỗng. Một bí mật
  bị ẩn vì thư mục chứa nó, chứ không phải vì tên của nó nằm trong danh sách.
* **Thư mục home của bạn là một thư mục rỗng.** Các thư mục dữ liệu và cài đặt
  của Haskap không được hiển thị; chỉ những đường dẫn broker nêu tên mới được gắn vào:
  bản cài của mục, mã nguồn đã ghim và adapter của nó, cùng các vị trí riêng của lượt chạy.
* **Không có mạng riêng.** Lối ra duy nhất của nó là một Unix socket sau một
  bộ chuyển tiếp (xem [Mạng theo từng tiến trình](#mạng-theo-từng-tiến-trình)). Không có mạng thì
  resolver của host cũng bị ẩn.
* **Một môi trường do Haskap ghi.** Chương trình nhận biến môi trường qua
  một file descriptor được kế thừa, nên bubblewrap và bộ chuyển tiếp không bao giờ mang
  token trong môi trường của chúng. Không biến nào trong shell của bạn đến được nó trừ khi adapter
  nêu tên.
* **Không có core dump.** Không tiến trình nào trong jail, và không thứ gì Haskap khởi động cho nó,
  có thể ghi core dump, thứ sẽ chứa bộ nhớ và token của nó.
* **Những gì manifest của nó cần, hoặc không có gì.** Image đã ghim của container làm
  thư mục gốc, các device node của GPU, một màn hình riêng hay một trình duyệt chỉ được thêm dựa trên
  manifest (`harness/entries/needs.py`). Một nhu cầu mà máy tính này không đáp ứng được
  sẽ khiến mục bị từ chối; nó không bao giờ bị bỏ qua.

Các client của gói chạy agent riêng của Haskap (`harness/subscription/claude_code.py`,
`codex_runtime.py` và các tệp khác) nhận một sandbox bubblewrap cùng loại,
với home rỗng và thư mục riêng. Một client tự gọi nhà cung cấp của nó
(Claude Code trên gói Claude) dùng chung mạng của máy tính; các công cụ riêng của nó
bị tắt, nên model không có shell ở đó.

Trên macOS, jail tương tự là một chính sách Seatbelt mặc định từ chối mọi thứ, được khởi động bởi
`sandbox-exec` dưới quyền bạn (`harness/platform/macos/macos_jail.py`); trên Windows, đó là một
AppContainer riêng cho lần khởi chạy, nằm trong một job object
(`harness/platform/windows/windows_jail.py`). Cả hai đều không có namespace, nên những gì bubblewrap
làm bằng cách sắp đặt thì ở đây được làm bằng cách nêu tên, và những gì nền tảng không có
cách biểu đạt thì bị từ chối trước khi bất cứ thứ gì khởi động. Xem [macos.md](../../install/macos.md)
và [windows.md](../../install/windows.md).

Một bước được đặt trên một máy sẽ chạy trong instance Incus riêng ở đó, với
cùng các cơ chế kiểm soát ([machines.md](../../guides/machines.md)).

**Kiểm tra nó.** `make sandbox-check` (`harness sandbox-check`) khởi động một probe
trong một jail được dựng giống jail của một mục trong danh mục (`harness/runtime/jail.py`)
và in ra, với mỗi đường dẫn thông tin xác thực mà Haskap giữ ngoài tầm với
(`sandbox.secret_paths`: token GitHub, các khóa và phiên đăng nhập đã lưu, SSH, git,
gh, netrc, Docker, GnuPG, keyring) và mỗi daemon socket trên máy tính này,
liệu jail có chạm tới được hay không. Sau đó nó khởi động một probe qua từng cơ chế giới hạn
các tiến trình của chính Haskap và kiểm tra những gì mỗi probe tự báo về mình
(`harness/runtime/confine_check.py`). Bất cứ thứ gì chạm tới được, hoặc một probe thất bại, đều
bị báo là chưa được cô lập (mã thoát 7). Nó cũng in nền tảng của máy này
bên cạnh nền tảng đã được kiểm chứng.

### Giới hạn các tiến trình của chính Haskap

Haskap giới hạn các tiến trình mà chính nó khởi động trên code nó không tin tưởng, bên ngoài
mọi jail, bằng Landlock và một bộ lọc seccomp (`harness/runtime/confine.py`):
bộ test của một thay đổi và các lần chạy lại (`harness/runtime/testing.py`,
`harness/checks/efficacy.py`), việc cài các gói Python mà dự án khai báo
cho một mục (`adapters/_shared/project_deps.py`), trình đọc tệp
đính kèm, các công cụ tài liệu, trình đọc tệp nén, các lệnh trong không gian làm việc của Haskap,
git trong bản sao làm việc và máy chủ model của một model cục bộ.

* **Landlock ABI 6 trở lên** giới hạn việc ghi vào thư mục riêng của tiến trình và một
  thư mục nháp, đồng thời giới hạn tín hiệu và abstract Unix socket trong cùng
  phạm vi giới hạn. Bộ test của một thay đổi, việc cài gói và trình đọc tệp
  đính kèm không đọc được dữ liệu, cài đặt, trạng thái và cache của Haskap ngoài thư mục riêng
  và các toolchain đã cài, cũng như các tệp
  thông tin xác thực của `sandbox.secret_paths` (SSH, git, gh, netrc, Docker,
  GnuPG, keyring, phiên đăng nhập của các gói coding) (`harness/runtime/untrusted.py`).
  Trình đọc tệp đính kèm, các công cụ tài liệu và các lệnh trong không gian làm việc cũng không
  đọc được thư mục home của bạn hay `/tmp` (`harness/runtime/confined_driver.py`).
* **Một bộ lọc seccomp với user notification** gửi mọi `connect`, `bind`
  và `listen` đến một supervisor bên ngoài tiến trình
  ([Những gì kernel thực thi](#những-gì-kernel-thực-thi)).
* **Một môi trường theo danh sách cho phép.** Tiến trình không nhận các biến
  có tên đánh dấu hoặc dẫn tới một bí mật (`*_TOKEN`, `*_SECRET`, `*_PASSWORD`,
  `*_API_KEY`, `AWS_*`, `KUBECONFIG`, `DOCKER_*` và các biến khác), `GITHUB_TOKEN`,
  `SSH_AUTH_SOCK` hay `DBUS_SESSION_BUS_ADDRESS`; nó chỉ nhận các biến
  trong `PASSED_ENV` (`harness/runtime/confine.py`).
* **Chặn khi lỗi (fail closed).** Nơi nào Landlock thấp hơn ABI 6, không có bộ lọc seccomp cho
  máy đó hoặc không có seccomp user notification, việc khởi động bị từ chối kèm
  lý do (`ConfinementRefused`) và không có gì chạy.
* **Kiểm tra sau khi khởi động.** Tiến trình bị giới hạn kiểm tra rằng `no_new_privs`
  đã được đặt và Landlock domain của nó từ chối cho nó gửi tín hiệu tới tiến trình đã khởi động nó,
  và nếu không thì từ chối chạy lệnh.

**Package index.** Các lần cài này không đọc `/etc/pip.conf`, `/etc/uv` và cài đặt pip, uv
riêng của bạn, vì chúng có thể chứa mật khẩu của
index: chúng chạy uv với `--no-config` (`adapters/_shared/project_deps.py`),
và một biến index có địa chỉ chứa mật khẩu sẽ không được truyền tiếp
(`harness/runtime/confine.py`). Để cài từ một mirror, hãy đặt `HASKAP_PYTHON_INDEX`,
`HASKAP_PYTHON_EXTRA_INDEX` (phân tách bằng dấu cách) hoặc `HASKAP_PYTHON_TRUSTED_HOST` trong
môi trường của Haskap. URL chứa tên người dùng hoặc mật khẩu sẽ không được dùng
(`harness/runtime/python_index.py`).

### Nơi Haskap khởi động tiến trình

"Nội dung agent" là bất cứ thứ gì một agent hoặc repository quyết định: tệp của nó,
cấu hình git của nó, lệnh của một model, một gói đã tải xuống.

| Thứ được khởi động | Nội dung agent | Ranh giới |
|---|---|---|
| Một lượt chạy (`harness host run`), supervisor của nó | khởi động các mục và agent; không chạy đầu ra nào của chúng | tài khoản của bạn, bên ngoài mọi sandbox; nó giữ model proxy, entry broker và bước kiểm tra lệnh rủi ro |
| Một mục trong danh mục, lượt của host agent, lượt của agent đã lưu, agent được tách ra, lượt của reviewer | có | jail riêng, do entry broker của lượt chạy khởi động, với bước kiểm tra lệnh rủi ro và model proxy ([Jail](#jail)) |
| Bộ giám sát kiểm tra chương trình (`haskap-exec-guard`, một chương trình Rust; bản tương đương bằng Python ở nơi chương trình chưa được build) | không; nó đọc đường dẫn và đối số của mỗi chương trình mà một mục khởi chạy, và không chạy chương trình nào | tài khoản của bạn, bên ngoài jail, với vai trò tiến trình cha của nó; nó hỏi bước kiểm tra lệnh rủi ro của lần chạy và từ chối khi có bất kỳ lỗi nào |
| Các agent riêng của Haskap (planner, khách mời của cuộc trò chuyện) | đầu ra của model | client của gói trong sandbox bubblewrap riêng (home bị ẩn), công cụ riêng của nó tắt, chỉ có công cụ của Haskap |
| Bộ test của một thay đổi và các lần chạy lại; việc cài các gói mà dự án khai báo | có | `confine.py` (Landlock, seccomp) chỉ với registries, từ `harness/runtime/untrusted.py` |
| Trình đọc tệp đính kèm, các công cụ tài liệu, trình đọc tệp nén, lệnh trong không gian làm việc | các tệp chúng đọc; một lệnh trong không gian làm việc | `confine.py` không có mạng |
| git trong bản sao làm việc | config và attributes của nó | `host_git.run_confined` (Landlock, không có mạng). `host_git.run` (tắt cài đặt lệnh, không có cấu hình toàn cục) chỉ được dùng trong các repository do Haskap tạo, như các ứng viên đã đóng băng và kho commit |
| Máy chủ model của một model cục bộ | không | `confine.py` chỉ với loopback, trong một systemd scope bị giới hạn theo bộ nhớ của model |
| Bước của một nhóm dành cho đồng đội | có | Haskap của họ, dưới các cơ chế kiểm soát của chính họ ([Nhóm](#nhóm)) |
| Một bước phát hành Git (push, pull request, merge) | không | tài khoản của bạn; nó giữ token GitHub |
| Setup: uv, các runtime đã ghim, Chrome qua `sudo apt` | không (digest đã ghim) | shell của bạn, khi bạn chạy `./setup.sh` |
| UI server, bản demo | không | tài khoản của bạn |

### Đường dẫn được bảo vệ và danh sách chặn

Các đường dẫn được bảo vệ của một lượt chạy (`harness host run --protected`, hoặc của riêng một bước kiểm tra)
và các đường dẫn trong danh sách chặn của cổng (`gate.denylist_paths` trong
`config/pipeline.yaml`: tệp CI, Dockerfile, định nghĩa triển khai, khóa)
được kiểm tra trên thay đổi: một thay đổi chạm vào, xóa hoặc di chuyển một trong số đó sẽ
bị bước kiểm tra cuối `protected_files` hoặc `denylist_paths` từ chối. Việc so khớp đường dẫn
chặn khi lỗi: một mẫu mơ hồ được tính là khớp. Các đường dẫn này không ở chế độ chỉ đọc trong lúc
làm việc: một mục có thể thay đổi chúng trong bản sao của nó, và bước kiểm tra sau đó
từ chối thay đổi.

### Vòng đời tiến trình

Một jail chết cùng tiến trình đã khởi động nó, và mọi thứ bên trong chết cùng
PID namespace của nó. Dừng sẽ kết thúc toàn bộ jail. Tạm dừng sẽ giữ lối ra của mục trước
(các yêu cầu mới chờ mà không được gửi), rồi dừng toàn bộ cây tiến trình của jail; một lần tạm dừng
tối đa một giờ, quá thời gian đó mục bị kết thúc. Một tiến trình bị giới hạn, và
mọi tiến trình mang token của nó, bị kill khi lệnh của nó kết thúc hoặc khi
tiến trình đã khởi động nó không còn nữa (`confine.py --parent`).

Một lượt chạy sống lâu hơn trang đã khởi động nó. **Dừng** gửi SIGTERM tới tiến trình
của lượt chạy, để nó có thể ghi bản ghi của mình, và kill toàn bộ cây 10 giây sau đó.
Haskap chỉ gửi tín hiệu tới một lượt chạy sau khi đã xác định đúng tiến trình đang
chạy nó: pid cùng thời điểm khởi động theo kernel và boot id, được kiểm tra
và gửi tín hiệu qua một pidfd (`harness/runtime/run_control.py`). UI dọn
các tiến trình con nó khởi động ngay khi chúng thoát
(`harness/runtime/child_reaper.py`).

## Quyền mạng

### Mạng theo từng tiến trình

Jail không có mạng riêng. Lối ra duy nhất của nó là một Unix socket tới một cổng của
lượt chạy:

* **Model proxy.** Mọi yêu cầu model của một mục đều đến proxy của Haskap với
  quyền được cấp của lượt chạy. Các công cụ mà nhà cung cấp tự chạy (tìm kiếm web,
  thực thi code của họ) bị từ chối trừ khi mục được phép dùng.
* **Host riêng.** Một mục có manifest nêu tên host (một cơ sở dữ liệu
  lỗ hổng, một package registry) chỉ kết nối đúng tới các host đó, trên cổng 443, qua
  `harness/entries/way_out.py`. Host của các nhà cung cấp model không bao giờ được nêu tên.
* **Một mục tiêu đã xác nhận.** Trình quét bảo mật kết nối tới đúng địa chỉ của
  ứng dụng bạn đã xác nhận, trên bất kỳ cổng nào.
* **Web công khai.** Một mục phải tự đọc các trang công khai bất kỳ
  (manifest `network.web: public`) nhận một network namespace có lối ra duy nhất
  là cổng của lượt chạy (`harness/platform/linux/netjail.py`): chỉ địa chỉ công khai,
  cổng 80 và 443, mỗi kết nối được tính vào giới hạn web của lượt chạy và
  được ghi lại.
* **Client riêng của một gói với phiên đăng nhập riêng** (Claude Code trên gói Claude)
  chỉ kết nối tới các host của gói đó, qua một cổng có danh sách cho phép.

Mọi thứ khác đều bị từ chối. Các kết nối tới host riêng của một mục và tới
web công khai, dù được phép hay bị từ chối, đều được ghi vào `hosts.jsonl` của lượt chạy. Xem
[Những gì mỗi mục nhận được](../../guides/entries.md#what-every-entry-gets).

Mọi tiến trình mà chính Haskap giới hạn đều nhận một quyền từ một tập cố định,
quyết định theo loại tiến trình đó (`harness/runtime/untrusted.py`, `NETWORK`).
Nơi nó chạy không cho nó thêm gì.

* **none**: hoàn toàn không có internet socket (không TCP, UDP hay raw), và Unix socket
  chỉ trong các vị trí riêng của nó.
* **registries**: các package registry, theo tên, qua proxy
  danh sách cho phép của Haskap (`terminal_net.AllowListProxy`): PyPI và
  `files.pythonhosted.org`, npm registry, cùng các index mà
  `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX`, `HASKAP_NPM_UPSTREAM` và
  `UV_DEFAULT_INDEX` nêu tên. Một index đã cấu hình trên loopback được kết nối trực tiếp,
  và trên loopback tiến trình kết nối được tới những gì chính nó đang lắng nghe. Không có UDP và không có
  DNS riêng: proxy phân giải tên của các registry.
* **loopback**: chỉ các cổng loopback mà cây tiến trình của chính nó lắng nghe; không có
  địa chỉ internet, không có địa chỉ LAN, không có dịch vụ nào khác của máy tính này. Các
  bài kiểm thử mã Rust của một thay đổi (`harness/runtime/rust_tests.py`; trên macOS là
  registries) và máy chủ model của một model cục bộ do Haskap chạy nhận quyền này
  (`harness/local_llm/server.py`). Model proxy của Haskap là client duy nhất của máy chủ đó:
  mọi yêu cầu vẫn đi qua các giới hạn và bản ghi của proxy.

| Thứ chạy | Quyền |
|---|---|
| Bộ test của một thay đổi, và các lần Haskap chạy lại nó (revert-and-rerun, fail-to-pass) | registries |
| Việc tải các crate mà mã Rust của một thay đổi nêu tên, không chạy gì trong đó | registries (chỉ crates.io) |
| Việc cài các gói Python mà dự án khai báo cho một mục | registries |
| `--version` của một runner, đọc tệp đính kèm, các công cụ tài liệu, lệnh trong không gian làm việc | none |
| git trong bản sao làm việc (và mọi filter nó nêu tên), trình đọc tệp nén | none |
| Các bài kiểm thử mã Rust của một thay đổi | loopback |
| Máy chủ model của một model cục bộ | loopback |

Không danh sách cho phép nào chứa nhà cung cấp model hay nhà cung cấp tìm kiếm, và không tiến trình
nào trong số này nhận khóa của nhà cung cấp hay bí mật phiên. Một địa chỉ cloud metadata
(`169.254.169.254`, `169.254.170.2`, `fd00:ec2::254`, `100.100.100.200`) bị
từ chối ở mọi chế độ. Một lần khởi động không nêu tên mạng nào, hoặc một loại tiến trình
mà Haskap không có mục tương ứng, bị từ chối trước khi bất cứ thứ gì chạy.

Một kết nối bị từ chối được báo trên đầu ra lỗi của chính tiến trình, mỗi
địa chỉ một lần, ví dụ: `haskap: connection to 10.20.30.40:80 refused (a private
or local network address): ...`.

### Những gì kernel thực thi

`harness/runtime/confine_net.py` cài một bộ lọc seccomp lên cây tiến trình
bị giới hạn và chạy một supervisor bên ngoài nó:

* Supervisor quyết định mọi `connect`, `bind` và `listen`. Nó sao chép
  socket và địa chỉ rồi tự thực hiện lệnh gọi trên bản sao của mình, nên một thread
  đổi địa chỉ sau bước kiểm tra cũng không được gì.
* Với tiến trình chỉ có registries, kết nối internet chỉ được tạo tới đúng địa chỉ và cổng
  của proxy, hoặc tới một địa chỉ loopback mà mọi socket đang lắng nghe có thể nhận nó
  đều thuộc một tiến trình trong cùng cây.
  Không phải cổng loopback khác, resolver cục bộ (`127.0.0.53`), các dịch vụ riêng của Haskap,
  hay một địa chỉ private, link-local, CGNAT hoặc công khai. Tiến trình
  không có mạng thì hoàn toàn không tạo kết nối internet nào.
* Một `bind` tới `0.0.0.0` hoặc `::` được chuyển thành loopback, nên ứng dụng
  chạy được qua `127.0.0.1` và `localhost` và không máy tính nào khác kết nối tới được. Một
  `bind` tới địa chỉ LAN hoặc công khai của máy tính này bị từ chối (EACCES).
* Một Unix socket chỉ được kết nối khi tệp của nó nằm bên dưới một vị trí
  tiến trình được phép ghi. Supervisor mở tệp và kết nối qua tệp đang mở
  đó, nên một đường dẫn bị đổi sau bước kiểm tra cũng không dẫn tới đâu khác.
* Tiến trình chỉ có registries và tiến trình không có mạng: không có UDP, raw hay các họ socket khác,
  không có Unix datagram socket, netlink chỉ cho thông tin định tuyến. Ở mọi chế độ:
  không có io_uring và không có TCP Fast Open.
* Cài đặt proxy do Haskap đặt và các cài đặt kế thừa bị bỏ đi. Một tiến trình
  xóa chúng, hoặc trỏ chúng tới proxy khác, cũng không kết nối được tới gì thêm:
  bộ lọc, chứ không phải cài đặt, mới là ranh giới.
* Nếu supervisor gặp lỗi, lệnh gọi bị từ chối. Nếu supervisor bị kill,
  cây tiến trình cũng mất theo. Không có seccomp user notification thì tiến trình
  không khởi động; nó không bao giờ quay về mạng mở.

### Những gì proxy danh sách cho phép thực thi

`terminal_net.AllowListProxy` phục vụ các tiến trình chỉ có registries và kiểm tra:

* Đích của `CONNECT`, hoặc host của một yêu cầu HTTP thường, được so khớp theo tên
  với danh sách cho phép sau khi chuẩn hóa (chữ hoa thường, một dấu chấm ở cuối, IDNA). Một
  địa chỉ viết dạng literal ở bất kỳ hình thức nào đều bị từ chối, trừ khi một index đã cấu hình được nêu tên bằng
  đúng literal đó.
* Proxy phân giải tên một lần và từ chối nếu bất kỳ địa chỉ nào là loopback,
  private, link-local, CGNAT, multicast, reserved hoặc unspecified. Nó kết nối tới
  địa chỉ đã kiểm tra, nên DNS rebinding không được gì. Một mirror của công ty ở
  địa chỉ private chỉ kết nối được khi `HASKAP_PRIVATE_INDEXES` nêu tên nó.
* Cổng 443 cho các registry công khai; một index đã cấu hình dùng cổng mà URL của nó
  nêu.
* Một tunnel phải mang TLS có ClientHello nêu tên host của chính tunnel (SNI)
  đúng một lần và không yêu cầu ClientHello mã hóa (ECH hoặc ESNI).
  Nếu không, proxy đóng tunnel và registry không nhận được gì. Điều này
  ngăn domain fronting qua SNI.
* Một redirect được trả lại cho client, không bao giờ được đi theo.

### Những gì không được bảo đảm

* Bên trong một tunnel, chỉ ClientHello đầu tiên được đọc. Haskap không giải mã
  TLS, nên một CDN định tuyến theo `Host` HTTP đã mã hóa vẫn có thể phục vụ
  một site khác của nó. Client, chứ không phải proxy, kiểm tra chứng chỉ
  của máy chủ.
* Một registry được phép có thể phục vụ bất kỳ gói nào nó lưu trữ, và việc cài sẽ chạy
  code riêng của gói bên trong tiến trình bị giới hạn.
* Máy chủ loopback của một tiến trình bị giới hạn được giữ khỏi các tiến trình bị giới hạn
  khác, chứ không phải khỏi các chương trình nằm ngoài cơ chế giới hạn của Haskap trên cùng
  máy tính.
* Quyền sở hữu loopback được kiểm tra lúc `connect`: một socket được trao cho tiến trình
  khác, hoặc một cổng được chia sẻ bằng `SO_REUSEPORT` sau bước kiểm tra, sẽ không được
  phân biệt.
* Một Unix socket do thứ khác tạo ra bên dưới các vị trí riêng của tiến trình thì
  vẫn kết nối tới được.
* Tra cứu một interface theo tên (`if_nametoindex`, một literal IPv6 có scope)
  cần datagram socket và sẽ thất bại trong tiến trình chỉ có registries và tiến trình không có mạng.

### Nhóm

Nhóm ([crews.md](../../guides/crews.md), `harness/crews/`) tắt trừ khi chủ sở hữu bật lên, việc này
cần mật khẩu của chủ sở hữu và một mã gửi qua email tới địa chỉ của chủ sở hữu (cùng bước kiểm tra như khi
đổi mật khẩu; mã bắt đầu cho việc này không bao giờ được chấp nhận cho việc kia). Sau đó Haskap lắng nghe
bằng Iroh (QUIC với TLS 1.3, mỗi Haskap được nhận diện bằng một khóa Ed25519 lưu trong thư mục
cài đặt, mode 600, không jail nào được thấy). Không thứ gì một lượt chạy khởi động có thể chạm tới nó.

* **Ai được kết nối.** Mọi yêu cầu trên một kết nối đều được kiểm tra theo khóa đã tạo ra nó
  (`node.authorize`): một người chủ sở hữu đã thêm ("trusted"); với một nhóm, chủ nhóm trên Haskap của
  thành viên và các thành viên trên Haskap của chủ nhóm ("crew"), hoặc người mà một người đáng tin đã giới thiệu vào
  nhóm; hoặc, chỉ trong lúc một liên kết đang mở hoặc một lượt thêm đang diễn ra, các tin nhắn thêm người và
  không gì khác. Kết nối từ mọi khóa khác bị đóng trước khi đọc tin nhắn. Xóa một
  người khỏi danh sách người của bạn chỉ để lại các nhóm bạn cùng tham gia; người bị đưa ra khỏi nhóm, hoặc đã
  rời nhóm, hoặc có nhóm đã kết thúc, sẽ không còn được cho vào nhóm đó nữa, và Haskap của một thành viên đã rời
  sẽ không nhận thêm gì từ nhóm, kể cả trước khi chủ nhóm biết.
* **Thêm một người.** Một liên kết mang một bí mật 128-bit dùng một lần và ngừng hoạt động sau 10
  phút hoặc một lần dùng; bí mật được so sánh trong thời gian hằng, và một khóa gửi năm bí mật
  sai trong vòng một giờ sẽ bị từ chối trong phần còn lại của giờ đó. Cả hai người so sánh sáu emoji (36 bit)
  được suy ra từ cả hai khóa, bí mật và một giá trị ngẫu nhiên từ mỗi Haskap trước khi một bên thêm
  bên kia, nên ai đó đã thay đổi liên kết trên đường đi sẽ bị phát hiện. Haskap của người tham gia chỉ gửi
  mã băm của giá trị của nó (một cam kết) và tiết lộ giá trị sau khi đã có giá trị của người mời, giá trị này được
  kiểm tra với cam kết (`harness/crews/invite.py`): không bên nào có thể chọn giá trị
  của mình sau khi đã biết giá trị của bên kia, nên kẻ đứng giữa không thể dò tìm một khóa hay một giá trị
  khiến emoji của hai bên khớp nhau, và chỉ có một lần đoán trong 2^36. Cả hai Haskap đều cần phiên bản này
  (liên kết là phiên bản 2); phiên bản cũ hơn bị từ chối kèm lời nhắn bảo cập nhật.
* **Những gì đi qua.** Tin nhắn là JSON có tiền tố độ dài, tối đa 2 MiB, với các trường được kiểm tra; một
  tệp gửi kèm tối đa 512 MiB và được kiểm tra theo SHA-256 của nó; chỉ bản sao của một bước và
  kết quả của nó được mang tệp, tối đa hai tệp cùng lúc từ một Haskap (tổng cộng tám), và chỉ
  khi đĩa còn trống 1 GiB. Haskap của một thành viên giữ tối đa 20 bước của một nhóm
  đang chờ quyết định, và xóa các bản sao của một bước đã xong sau một giờ và bản ghi của nó
  sau một tuần. Chỉ Haskap của chủ nhóm
  gửi cuộc trò chuyện của nhóm, và Haskap của thành viên chỉ nhận nó từ chủ nhóm đó. Tin nhắn của một thành viên
  được nói trên Haskap của chủ nhóm dưới danh nghĩa của họ (đánh dấu bằng khóa và tên của họ), và Haskap
  được cho biết ai đã nói. Không khóa, phiên đăng nhập, gói thuê bao hay tệp nào của chủ sở hữu đến tay
  đồng đội. Những gì Haskap của đồng đội nói là nó chạy được chỉ đến planner dưới dạng tên các
  kiểu của một mục trong danh mục và một kết nối; một lời từ chối gửi lại chỉ mang nội dung của nó khi
  là lời từ chối (không được phép, sai định dạng), không bao giờ mang văn bản lỗi, thứ có thể nêu tên các tệp
  của máy tính này; và lời từ chối của Haskap khác được hiển thị, đánh dấu là của họ, trên một dòng.
* **Bước của đồng đội.** Một bước được đề nghị cho Haskap của thành viên chỉ đến từ chủ nhóm của nhóm đó,
  với các trường được kiểm tra và một bản sao của bản sao làm việc của lượt chạy dưới dạng tệp tar chỉ gồm tệp và thư mục thường
  (không bao giờ có `.git`, liên kết hay tệp đặc biệt; mỗi đường dẫn được kiểm tra trước khi ghi, tối đa
  50.000 tệp). Nó chạy ở đó như mọi lượt chạy khác, trong các jail của Haskap đó, bằng các kết nối
  của chính người đó. Một mục yêu cầu xác nhận trước khi chạy không bao giờ được khởi động khi chưa có
  xác nhận của người đó, bất kể chế độ Công việc nhóm của họ. Trên Haskap của chủ nhóm, kết quả chỉ được nhận
  từ Haskap mà bước đã được đề nghị cho, và chỉ kết quả đầu tiên. Thay đổi của nó là một Git patch
  được kiểm tra trước khi `git apply` chạy (bị giới hạn, như mọi lệnh gọi Git của một lượt chạy): không có đường dẫn tuyệt đối, không có
  `..`, không có gì trong `.git`, không tạo liên kết. Đầu ra của nó là các tệp thường với tên đã kiểm tra, và
  sau đó các bước kiểm tra của Haskap kiểm tra bước đó như với mọi bước khác.
* **Cài cho bước của đồng đội.** Một bước được đề nghị cho Haskap của thành viên mà mục của nó chưa được
  cài ở đó không bao giờ tự cài gì: người đó chọn **Cài và chạy** (hoặc
  **Có, và cài**), trừ khi họ đã bật **Cài những gì các bước của nhóm này cần** cho nhóm
  đó, mặc định tắt. Dù thế nào, đó cũng là lần cài mục trong danh mục do chính Danh mục thực hiện (cùng
  các bước kiểm tra, cùng trình cài), không bao giờ là thứ gì chủ nhóm gửi tới; giấy phép, đăng nhập hay
  xác nhận của một mục vẫn hỏi người đó. Một bước chờ người phụ trách quá lâu chỉ chạy trên Haskap
  của chủ nhóm qua lượt chạy của chính chủ nhóm, như mọi bước khác của nó (jail và kết nối riêng của nó).
  Một agent lập trình thay thế cho agent khác (quy tắc mặc định của nhóm, để không ai phải cài) là một
  mục trong danh mục đã được cài sẵn trên Haskap của thành viên đó, được chọn từ những gì Haskap của họ báo là
  có, và được đề nghị cho nó như mọi bước khác: Haskap của họ kiểm tra lời đề nghị và chạy nó theo
  chế độ Công việc nhóm, chế độ duyệt và các kết nối của chính họ.
* **Agent của đồng đội.** Định nghĩa của một agent đã lưu đi kèm cuộc trò chuyện của nhóm để các
  thành viên có thể **Lưu bản sao**; bản sao được nhập như mọi tệp agent khác
  (`custom.import_agent`), nên nó không có thêm ngữ cảnh dự án, quyền truy cập web, chuỗi model hay
  quyền hạn nào.
* **Relay.** Khi hai Haskap không kết nối trực tiếp được với nhau, các relay công khai của n0 chuyển
  lưu lượng đã mã hóa; chúng thấy hai khóa cùng kích thước và thời điểm của lưu lượng, không thấy nội dung.

## Thông tin xác thực

**Khóa của nhà cung cấp.** Các yêu cầu dùng khóa API đi qua model proxy
(`harness/runtime/proxy.py`), nơi giữ các khóa. Một mục, hoặc agent riêng của Haskap
trên một kết nối không phải gói (`harness/haskap_agents/gateway.py`),
nhận một grant token không có ý nghĩa gì bên ngoài proxy đã cấp nó. Mọi
yêu cầu proxy chuyển tiếp đều được ghi vào `proxy.jsonl` của lượt chạy. Công việc bắt đầu
từ trang dùng khóa đã lưu trong **Cài đặt > Model**
(`provider-keys.json` trong thư mục cài đặt, mode 600, bị ẩn khỏi mọi
jail), không bao giờ dùng khóa được export trong shell. Trang không bao giờ nhận lại khóa,
chỉ các ký tự đầu và bốn ký tự cuối, và việc lưu khóa không gửi gì tới
nhà cung cấp. Một kết nối đã ngắt sẽ không được khôi phục bởi khóa export trong
shell cho đến khi một khóa được lưu hoặc tài khoản đăng nhập lại
([providers.md](../../models/providers.md)).

**Đăng nhập gói.** Claude Code, Codex, Kimi Code CLI và GitHub Copilot CLI
giữ phiên đăng nhập trong các thư mục riêng mà Haskap dành cho chúng, không jail nào khác
được thấy. Khi một trong số chúng chạy agent riêng của Haskap, nó chạy trong một sandbox bubblewrap
riêng với home rỗng; các công cụ riêng của nó bị tắt và công cụ
duy nhất của nó là công cụ của Haskap, phục vụ qua MCP. Haskap ghi cấu hình
của runtime và bỏ qua các hướng dẫn, hook, skill và plugin được cài cắm trong
home hoặc thư mục làm việc của nó. Trang nhận email, gói và
trạng thái của tài khoản, không bao giờ nhận token. Cài đặt Claude Code do tổ chức quản lý vẫn áp dụng
bên trong sandbox riêng của Claude Code.

Khi client của một gói chạy dưới dạng mục trong danh mục trong một lượt chạy, nó chỉ giữ
quyền được cấp của lượt chạy và kết nối tới gói của nó qua proxy của Haskap, với một ngoại lệ: Claude
Code trên gói Claude, trên máy tính này, dùng phiên đăng nhập riêng, nên thư mục
chứa phiên đó được gắn vào jail của nó, nơi các lệnh nó chạy có thể đọc được. Jail
của nó chỉ kết nối tới Anthropic. Trên một máy khác, phiên đăng nhập của nó vẫn ở trên máy tính này,
và proxy của Haskap gửi các yêu cầu của nó bằng access token của gói
(`harness/subscription/claude_relay.py`).

**Khóa GLM Coding Plan.** Khóa chỉ được đưa cho một tiến trình Claude Code, dưới dạng
`ANTHROPIC_AUTH_TOKEN`, không bao giờ cho lượt chạy, công cụ hay mục nào. Tiến trình đó có
thư mục cấu hình riêng, không bao giờ đọc phiên đăng nhập Claude, và chạy trong một
sandbox có lối ra duy nhất là một cổng có danh sách cho phép tới endpoint coding của Z.ai.

**Token GitHub.** Token không bao giờ hiện ra trong jail. **Ngắt kết nối** xóa
token đã lưu và ghi lại việc ngắt kết nối, nên cả token đó lẫn
`GITHUB_TOKEN` được export đều không được dùng lại cho đến khi bạn kết nối. Mọi nơi giữ token đều kiểm tra lại
trước khi gửi token (`harness.github.auth.require_current`), nên
việc phát hành, fetch, clone và danh sách repository bị từ chối mà không có
yêu cầu nào đến GitHub. Haskap không thu hồi token trên GitHub; hãy xóa nó
trong cài đặt token của GitHub.

## Hạn chế

### Nền tảng

Đã kiểm chứng trên một máy tính: Ubuntu 26.04.1 LTS, x86_64, kernel 7.0, bubblewrap
0.11.1, Landlock ABI 8, có seccomp user notification và unprivileged user
namespace. `make sandbox-check` in các phiên bản của máy này bên cạnh
các phiên bản đã kiểm chứng.

Được hỗ trợ nhưng chưa kiểm chứng: các hệ thống Linux x86_64 khác, và các hệ thống Linux ARM64
(aarch64), với kernel 6.12 trở lên (Landlock ABI 6), bubblewrap và
unprivileged user namespace. Trên những host như vậy, một công cụ có thể cần một mục `/etc`
mà danh sách cho phép không có.

macOS (ứng dụng Mac, alpha): jail là các chính sách Seatbelt. macOS không có network
namespace và không kiểm tra từng chương trình mà một tiến trình khởi động, nên một mục cần
một trong những thứ đó, một màn hình, container, GPU, web công khai hay khả năng chặn bắt sẽ bị
từ chối ở đó, hoặc chạy trong Linux VM tùy chọn. Apple đã ngừng khuyến nghị
`sandbox-exec`; Haskap kiểm tra nó lúc khởi động và từ chối chạy lệnh khi không có
nó ([macos.md](../../install/macos.md)).

Windows: thử nghiệm; đã chạy trên một PC Windows 11 (x64), chưa chạy trên Windows 10
hay Windows on Arm ([windows.md](../../install/windows.md)).

Bị từ chối thay vì chạy với mức giới hạn yếu hơn:

* Kernel Linux có Landlock thấp hơn ABI 6 hoặc không có seccomp user
  notification, và các host cấm unprivileged user namespace (bubblewrap
  không khởi động được).
* Các hệ thống cài công cụ cơ bản bên ngoài `/usr` (Nix, Guix): jail
  chỉ hiển thị các vị trí hệ thống trong danh sách cho phép của nó.

Không được hỗ trợ và chưa test: WSL, container chạy Haskap, và các kiến trúc
bộ xử lý khác ngoài x86-64 và ARM64. Cơ chế giới hạn có số syscall cho aarch64,
nhưng chưa từng được chạy trên Linux ARM64.

Hạn chế đã biết: các lệnh cài qua snap không chạy trong jail, và cấu hình pip và uv
của host không được đọc.

### Git

Git của Haskap (`harness/runtime/host_git.py`) cần git 2.45.1 trở lên. Nó
dựa vào các cài đặt ngăn repository nêu tên một lệnh để chạy:
`core.hooksPath` và `credential.helper` rỗng (git 2.9),
`protocol.<name>.allow` (2.12), `GIT_CONFIG_GLOBAL` (2.32), `core.fsmonitor=false`
được hiểu là tắt (2.36), `GIT_NO_LAZY_FETCH` (2.45.0), và việc upload-pack từ chối
lazy fetch kèm kiểm tra quyền sở hữu khi clone cục bộ (CVE-2024-32004, 2.45.1). Một
git báo phiên bản cũ hơn, hoặc không báo phiên bản, sẽ không được chạy: các lệnh gọi git thất bại kèm
lý do. Git cũ hơn của một bản phân phối dù đã backport các bản sửa cũng bị từ chối.
Git của Ubuntu 26.04 (2.53) đủ mới. Nơi git của máy tính
cũ hơn (Ubuntu 24.04 có 2.43), `./setup.sh` build git 2.53.0 từ tarball
mã nguồn, được kiểm tra với sha256 trong `sha256sums.asc` có chữ ký của kernel.org,
vào thư mục riêng dưới thư mục toolchains (`harness/runtime/own_git.py`).
Sau đó các lệnh gọi git của Haskap chạy bản build đó, được kiểm tra phiên bản như mọi git khác,
và các remote https dùng libcurl với chứng chỉ CA của hệ thống. Nguồn: release
notes của git (2.9.0, 2.12.0, 2.32.0, 2.45.0, 2.45.1, 2.39.4) và tài liệu hướng dẫn git,
git-config và git-upload-pack trên git-scm.com.

**Submodule.** Mọi lệnh gọi git của Haskap đều ghim `diff.submodule=short` và
`status.submoduleSummary=false`, nên việc đọc một thay đổi không bao giờ khởi động git bên trong một
submodule, và diff driver hay lệnh khác mà cấu hình riêng của submodule
nêu tên sẽ không chạy. Một submodule bị di chuyển hiện dưới dạng commit id cũ và mới
của nó (`tests/security/test_git_submodule_diff.py`). Haskap không bao giờ yêu cầu git
fetch hay cập nhật một submodule. Nội dung của submodule không được review hay
kiểm tra.

**Bản ghi phát hành.** Nhật ký phát hành, các quyết định duyệt và
bản ghi về thay đổi đã kiểm tra chỉ được bảo vệ bằng quyền tệp của
thư mục lượt chạy, không jail nào được thấy. Chúng không được ký. Trước mỗi
bước phát hành, Haskap đọc lại thay đổi đã kiểm tra, branch và remote.

### Các hạn chế khác

**Jail giảm rủi ro; nó không phải là cô lập tuyệt đối.** Điều này áp dụng cho cả các mục
có sẵn lẫn agent đã lưu. Agent đã lưu không thể có nhiều quyền truy cập hơn
host agent của nó, nhưng hướng dẫn của nó có thể khiến nó dùng quyền đó một cách tệ hại, ví dụ
viết code kém trong bản sao của nó hoặc đưa ra một bản tường thuật sai. Các bước kiểm tra,
review độc lập và sự phê duyệt của bạn có mặt để xử lý điều đó.

**Các bước kiểm tra thay đổi của Haskap có thể đọc phần lớn máy của bạn.** Bộ test
của một thay đổi và việc cài gói của dự án chỉ ghi vào thư mục riêng của chúng,
chỉ kết nối tới những gì quyền mạng của chúng cho phép, và không đọc được các thư mục
của Haskap hay các tệp thông tin xác thực liệt kê trong
[Giới hạn các tiến trình của chính Haskap](#giới-hạn-các-tiến-trình-của-chính-haskap).
Chúng có thể đọc phần còn lại của những gì tài khoản của bạn đọc được, như các dự án
khác của bạn, vì bộ test cần các toolchain đã cài trong thư mục home
của bạn. Bộ test là code mà một agent có thể đã viết. Thông tin xác thực
lưu ở bất kỳ nơi nào khác thì không được bảo vệ.

**Những gì được sao chép vào một lượt chạy đều hiển thị với các mục của nó.** Bản sao
Git repository của lượt chạy chứa các tệp đã commit, kể cả tệp trông giống bí mật mà git
theo dõi. Một thư mục không phải Git repository được sao chép mà không kèm các tệp
trông giống bí mật (`secret_paths` của cổng: tệp dotenv, khóa, chứng chỉ,
`credentials*`, `.ssh` và `.aws`), các đường dẫn thông tin xác thực của
`sandbox.secret_paths` và các thư mục riêng của Haskap nếu chúng nằm bên trong, và
lượt chạy nêu tên những gì nó đã bỏ ra (`harness/host/cli.py`); một bí mật mang tên khác
vẫn bị sao chép. Bước quét bí mật
kiểm tra thay đổi, chứ không kiểm tra những gì bản sao đã chứa từ trước.

**Nội dung lấy về là không đáng tin.** README của một phụ thuộc, một trang web hay một
thông báo lỗi từ xa có thể chứa hướng dẫn. Jail giới hạn nơi một
hướng dẫn bị chèn vào có thể ghi và những gì nó có thể chạm tới. Không gì giới hạn những gì một
agent có thể bị thuyết phục viết bên trong bản sao làm việc của chính nó, thứ sau đó sẽ đi
qua các bước kiểm tra và review như mọi thay đổi khác.

**Reviewer từ ít họ model thì có tương quan.** Khi chỉ kết nối hai hoặc ba họ,
mọi reviewer của một thay đổi đều đến từ số ít họ không tạo ra
thay đổi đó, nên các kết luận của chúng có tương quan với nhau.

**Sự cố gián đoạn khiến thay đổi không được review.** Nếu không có model nào thuộc họ khác được
kết nối hoặc dùng được, thay đổi được đánh dấu là chưa review, và chỉ bạn mới
duyệt được.

**Giới hạn chi tiêu và yêu cầu có những điểm hở.** Những gì Haskap không giới hạn được nằm trong
[billing-and-limits.md](../../models/billing-and-limits.md#what-haskap-cannot-limit).

**Một phiên bản đã ghim có thể có lỗ hổng đã biết.** Bản ghim giữ một chương trình
nguyên vẹn; nó không giữ chương trình khỏi các lỗi được phát hiện sau này. Cảnh báo
phụ thuộc của GitHub liệt kê các lỗ hổng như vậy trong các lockfile của repository này: vào
ngày 2026-12-07, có 200 (7 nghiêm trọng, 102 cao), gần như tất cả trong các gói npm mà các mục
trong danh mục phụ thuộc vào. Haskap giới hạn những gì một phụ thuộc bị khai thác có thể làm:

* Nó chạy bên trong jail của mục: chỉ ghi vào các vị trí riêng của lượt chạy, không
  đọc được thông tin xác thực của bạn, dữ liệu của Haskap hay các dự án khác của bạn, và chỉ kết nối tới
  các host mà manifest của mục nêu tên.
* Nó không bao giờ giữ khóa thật. Mục nhận một quyền được cấp ngắn hạn mà chỉ
  model proxy của Haskap chấp nhận, với các giới hạn chi tiêu và yêu cầu của nó.
* Lệnh của nó đi qua bước kiểm tra lệnh rủi ro, và những gì lượt chạy tạo ra đi
  qua các bước kiểm tra, review và sự phê duyệt của bạn trước khi đến được
  dự án của bạn.

Những gì điều này không bao quát: một lỗi trong tiến trình riêng của Haskap, trong bubblewrap hay trong
kernel; và tác hại bên trong lượt chạy, như một đầu ra sai hoặc bị hỏng, thứ mà
các bước kiểm tra và review có mặt để phát hiện. Các phụ thuộc riêng của Haskap
(`requirements.lock`, của ứng dụng desktop) được nâng cấp trong các bản phát hành Haskap; phụ thuộc của
một mục được nâng cấp cùng một bản ghim mới của mục, trung thành với upstream của nó, và các
test của nó được chạy lại.

**Khóa chỉ có tác dụng cục bộ.** Các khóa của Haskap dùng `flock`, vốn không phối hợp được hai
máy tính dùng chung một thư mục dữ liệu.

**Audit log không chống giả mạo.** `audit.jsonl` chỉ ghi nối thêm với một lần
fsync mỗi dòng, chịu được sự cố sập nhưng không chịu được việc chỉnh sửa.

**Dùng từ xa phụ thuộc vào gateway của bạn.** Cấu hình Caddy được tạo ra phục vụ
HTTPS bằng cơ quan cấp chứng chỉ riêng của nó, yêu cầu chứng chỉ thiết bị trong
lúc bắt tay TLS và sau đó từ chối các địa chỉ không phải private; tường lửa của host mới là
vành đai thật sự. Chứng chỉ thiết bị và phiên thiết bị là thông tin xác thực
kiểu bearer nằm trong kho chứng chỉ và bộ nhớ trình duyệt của thiết bị đó. Haskap
không được thiết kế để đối mặt trực tiếp với internet
([remote.md](../../install/remote.md#https-gateway)).

**Một chủ sở hữu.** Giao diện được thiết kế cho một người. Mã qua email chỉ
mạnh bằng hộp thư của chủ sở hữu và tài khoản mail gửi mã: hãy bảo vệ
cả hai ([access.md](../../install/access.md)).
