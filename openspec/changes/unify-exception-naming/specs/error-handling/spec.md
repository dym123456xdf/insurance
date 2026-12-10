# Spec Delta

## ADDED Requirements

### Requirement: 异常类的命名与归属统一

后端自定义异常类 SHALL 以 `Exception` 结尾，MUST NOT 使用 `Error` 后缀。异常类的后缀 MUST 表达"这是一个可捕获、可归类、可解释的失败"，MUST NOT 让读者误以为它是不可恢复的进程级致命错误。

承载异常定义的模块 SHALL 命名为 `exceptions.py`（`app/core/exceptions.py`、`app/infra/exceptions.py`、`app/rag/exceptions.py`、`app/modules/<模块>/exceptions.py` 等），MUST NOT 命名为 `errors.py` 这类无法表明内容的名字。

模块自有异常类 SHALL 定义在该模块（或该层）的 `exceptions.py` 中，MUST NOT 散落在功能模块内；一个模块会抛出的自定义异常，MUST 可通过阅读该模块的 `exceptions.py` 完整获知。

依赖故障判定清单这类"异常归类清单" MAY 与异常类定义同处一个 `exceptions.py`，其元素 MUST 全部为异常类型，MUST NOT 混入错误对象或错误消息；清单的命名 MUST 与其内容一致。

#### Scenario: 异常类名见名知义
- **WHEN** 维护者阅读一个后端异常类
- **THEN** 类名以 `Exception` 结尾，可直接判断其严重级别（业务失败 / 依赖故障 / 配置错误），MUST NOT 出现以 `Error` 结尾、暗示进程级致命错误的命名

#### Scenario: 异常定义文件可直接定位
- **WHEN** 维护者需要查找某个后端模块会抛出的自定义异常
- **THEN** 该模块的 `exceptions.py` 列出全部自定义异常，MUST NOT 出现名为 `errors.py` 的文件承载异常定义

#### Scenario: 异常清单命名与内容一致
- **WHEN** 读取依赖故障判定清单
- **THEN** 清单名称表明其内容是异常类型，列表内每一项均为异常类，MUST NOT 是错误对象或错误消息

#### Scenario: 归类清单刻意排除的项保持排除
- **WHEN** 依赖故障判定清单被构造
- **THEN** 清单 MUST NOT 包含笼统的通用异常基类，也 MUST NOT 包含 RAG 层有意的降级信号异常（重排不可用时降级为融合序的行为 MUST NOT 被破坏）

### Requirement: 对客文案与对外错误契约各归其位

对客文案 SHALL 集中在唯一的事实来源中，MUST NOT 分散在多个模块；同一句对外文案 MUST NOT 存在多个导入路径。

机器可读的错误码与响应体字段集合 SHALL 集中在对外错误契约模块中，与对客文案分开；错误契约模块 MUST NOT 定义任何面向用户的文案文案常量。

#### Scenario: 对客文案只有一个来源
- **WHEN** 需要新增或修改一句面向用户的文案
- **THEN** 该文案定义在对客文案的唯一事实来源中，MUST NOT 在其它模块再定义或再导出一份

#### Scenario: 错误契约模块不含文案
- **WHEN** 查看对外错误契约模块的内容
- **THEN** 其中只有机器可读的错误码、响应体字段集合与翻译规则，MUST NOT 含有面向用户展示的文案常量

#### Scenario: 同一文案只有一条导入路径
- **WHEN** 某个模块需要使用一句对客文案
- **THEN** 它从唯一的事实来源导入，MUST NOT 经由中间模块转手再导出

### Requirement: 异常重命名不得改变对外错误契约

异常类名、异常定义文件名与依赖故障清单常量的重命名 SHALL 为纯内部变更，MUST NOT 改变任何对外可观察行为：HTTP 状态码、错误码字符串、错误响应体结构、流内错误事件载荷 MUST 逐字不变。

#### Scenario: 对外错误响应不受重命名影响
- **WHEN** 业务异常、系统异常、未预期异常分别在接口路径上触发
- **THEN** 响应的状态码、错误码与响应体结构与重命名前完全一致

#### Scenario: 流内错误契约不受重命名影响
- **WHEN** 对话流中发生业务异常或系统异常
- **THEN** 流内 `error` 事件的载荷结构与错误码与重命名前完全一致

#### Scenario: 前端无需同步改动
- **WHEN** 后端完成异常重命名
- **THEN** 前端无需任何改动即可继续正确处理错误响应
