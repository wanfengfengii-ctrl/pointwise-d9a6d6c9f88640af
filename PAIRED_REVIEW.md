# 双桌复核试点接口

试点开办前，两桌各自登记同号、同范围的班次，并持有同一张正式印页。本地页号及发行号可以不同。随工程的双桌启动夹具在 `WorkshopServer` 实例开始接单前，通过可选的 `paired_trial` 设置提供 `desk`、`peer_url`、`shift_id`、`diagram_id`、`page_id`。`desk` 为本站 `L` 或 `R`，`peer_url` 为另一桌的 HTTP 根地址，`page_id` 为本站正式页号。试点只使用这两个固定桌位。未配试点时使用原服务。试点在空白业务范围开办，重开使用原库和原试点设置。两桌各自保存本站实绩，经 HTTP 联系。

原 `POST /comments` 在试点印页及原班次的 `[start, end)` 窗口内首次成功签收时，形成试点原项。一个首执可有多卡项，整笔签收对应一项桌内事实，各卡项共享该签收位置。原首执的内容和复领规则继续生效，试点外的圈选和单桌班册继续使用原接口。已有单桌班册可按原号查询。试点截止位置只计算班内的成功签收、转出、接收和首次办结，按本站成立顺序从 1 连号，同结果复领不增加位置。

## 移交和办理

| 方法和路径 | 请求与成功响应 |
| --- | --- |
| `POST /review-transfers` | 传 `transfer_id`、`item_id`、`to_desk`。`item_id` 为本站试点原项目号，`to_desk` 为另一桌。首次成功返回 201 及转出单对象。 |
| `POST /review-transfers/receive` | 在接桌将完整转出单对象作为请求体提交。首次成功返回 201 及接收记录，记录含 `origin`、`transfer_id`、`desk`、`seq`、接桌的本地 `item_id`。 |
| `POST /reviews/{item_id}/resolve` | 按原入口传 `conclusion`。原桌转出后失去办结资格。接桌按接收记录中的本地项目号办理。成功结果保留原入口的 `item_id`、`status` 和 `conclusion`。 |

转出单含 `transfer_id`、`shift_id`、`origin`、`to_desk`、`seq`、`receipt` 和 `printed`。`origin` 为 `{desk, item_id}`，指向原复核项。`seq` 是该转出在原桌的位置。`receipt` 是原首执对象，与原桌按请求号回读的结果一致。`printed` 含原桌印页的 `page_id`、`edition_id`、`page_key`，及卡片的 `card_id`、`page_order`、`text`。上述本地号按其所属桌解释。接收记录的 `seq` 属于接桌。两桌相同的本地项目号仍可代表独立原项。

转出号在发出桌内有效，接收按发出桌和转出号识别原单。接桌只能接收属于自己的正式转出。每个原项只能转交一次，已办结原项和接收所得的本地项目均无转出资格。`GET /reviews/outstanding` 只列当前有资格在本站办结的待办，收到的试点项列接桌本地 `item_id` 和 `origin`，沿用原 `diagram_id`、`request_id` 筛选含义。原桌转出后，该项从原桌待办移除。

成功同号同参重投返回 200 及原响应对象。成功号改参、已知转出单的业务内容不符或资格冲突返回 409。未找到原项或正式转出返回 404，无效输入返回 422。暂时无法核实的转出单不能作为成功接收的依据。标识符和错误响应对象沿用原 HTTP 约定。

## 正式班册

`POST /paired-handovers` 传 `shift_id`、`book_id`。任一试点桌可签册，册号在签册桌内有效。首次成功返回 201 及 `{shift_id, book_id, desk_cuts, entries}`。`desk_cuts` 含 `L`、`R` 两桌的整数截止位置。班册覆盖开办请求前两桌已经成立的全部班内事实，且只纳入成功回应前已经成立的事实。各桌前缀完整，接收及接桌结论入册时，对应转出以及原桌在该转出以前的班内事实也入册。

按 `origin.desk`、`origin.item_id` 顺序列 `entries`，同一原项只列一行。每行含 `origin`、`receipt`、`printed`、`intake`、`transfer`、`receive`、`resolution` 和 `status`。`intake` 含签收的 `desk`、`seq`。入册的 `transfer` 和 `receive` 分别为该项的转出单与接收记录，入册的 `resolution` 含结论的 `desk`、`seq`、`conclusion`。未纳入的转出、接收和结论字段为 `null`。`status` 为 `pending`、`in_transit`、`received_pending` 或 `resolved`，依次表示原桌待办、在途、接桌待办或办结。接收和班册中的 `receipt` 及 `printed` 均指向原项原印出处。

等待对桌依据时，本站仍可签收及办理已有资格的复核。两桌都可达时，即使期间仍有新业务也能签册。短缺一桌的封册依据时返回 503，该次请求无正式册。`GET /paired-handovers/{book_id}` 在签册桌只读查询，未知册号返回 404。成功后同号同参重投为 200，返回与首次成功相同的对象。已成功号改参返回 409。回读及成功复领在重开后继续有效。

## 小型业务样例

- 两桌均空时签册，`desk_cuts` 为 `{"L":0,"R":0}`，`entries` 为空。
- L 签收 X 并转出，R 尚未接收。此时签册得到 `{"L":2,"R":0}`，X 仅一行 `in_transit`，原桌尝试办结返回 409。R 接收并办结后再签，新册截止为 `{"L":2,"R":2}`，只有一行 X 的 `resolved`，两侧交接与结论均可核对。旧册仍为在途。
- L 已签收 X、Y。一次封册期间，L 先办完 Y 再转出 X，R 接收并办结 X。如果该册纳入 R 的接收，册中的 L 截止至少为 4，并包含 Y 办结和 X 转出。
- R 的封册依据暂不可取得时，L 的合法签收和本地办结仍可成功。该次空缺依据的封册返回 503，按号查询返回 404。

`python3 -B paired_trial.py` 核验两桌普通业务与夹具。试点接口完成后，`python3 -B paired_trial.py --exercise` 运行试点请求链路。两个命令均在临时库中运行，断言失败返回非零。原业务的完整回归入口为 `python3 -B check_project.py`，原工作日演示为 `python3 -B demo.py`。
