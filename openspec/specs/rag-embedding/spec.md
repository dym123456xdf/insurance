# rag-embedding Specification

## Purpose

定义 RAG 向量化链路的能力契约：embedding 模型如何选型与配置、向量维度与模型原生维度如何绑定、embedding 模型与向量库如何保持一致，以及本地部署的可用性前提。该能力保证「换了 embedding 模型但忘了重建向量库」这类静默失真不会发生。

## Requirements

### Requirement: embedding 模型本地部署与可配置

系统 SHALL 通过本机 Ollama 服务获取 embedding 向量，MUST NOT 调用远程 embedding API（保险条款与用户对话内容 MUST NOT 离开本机）。embedding 模型名 SHALL 由环境变量 `EMBEDDING_MODEL` 指定，默认值为 `bge-m3`；向量维度 SHALL 由环境变量 `EMBEDDING_DIMENSIONS` 指定，默认值为 `1024`。

#### Scenario: 使用默认 embedding 模型
- **WHEN** 未显式配置 `EMBEDDING_MODEL`
- **THEN** 系统使用 `bge-m3` 作为 embedding 模型

#### Scenario: 配置覆盖默认模型
- **WHEN** 配置 `EMBEDDING_MODEL` 为其它本地模型名
- **THEN** 系统使用该模型生成向量，且不访问任何远程 embedding 服务

#### Scenario: 向量化在本机完成
- **WHEN** 系统对一段保险条款文本生成向量
- **THEN** 该向量由本机 Ollama 服务返回，过程中不向外部服务发送该文本

### Requirement: 向量维度 MUST 与模型原生维度一致

配置的向量维度 MUST 等于 embedding 模型的原生输出维度。`bge-m3` 的原生维度为 `1024`，且 MUST NOT 通过截断维度来缩减向量长度——MUST NOT 配置小于模型原生维度的值。系统 SHALL 在启动期校验配置维度与模型原生维度是否一致；不一致时 MUST 启动失败，并给出指明「当前模型原生维度」的错误信息，MUST NOT 以错误的维度静默继续。

#### Scenario: 维度与模型原生维度一致
- **WHEN** 配置 `bge-m3` 且 `EMBEDDING_DIMENSIONS=1024`
- **THEN** 系统启动成功，生成的向量长度为 1024

#### Scenario: 维度配置小于模型原生维度
- **WHEN** 配置 `bge-m3` 且 `EMBEDDING_DIMENSIONS=512`
- **THEN** 系统启动失败，错误信息中明确指出 `bge-m3` 的原生维度为 1024

#### Scenario: 启动期记录实际生效的模型与维度
- **WHEN** 系统启动并完成 embedding 模型初始化
- **THEN** 日志中记录一条包含实际模型名与向量维度的信息，可据此确认配置是否生效

### Requirement: 向量库 MUST 与 embedding 模型绑定

向量库 collection MUST 与产生其中向量的 embedding 模型绑定：系统 SHALL 在 collection 的元数据中记录生成该 collection 的 embedding 模型名，并在启动期比对当前配置的模型名。不一致时 MUST 启动失败，并提示需要 drop 该 collection 后重建，MUST NOT 继续使用旧向量进行检索。embedding 模型变更后 MUST 重建 collection 并重新入库，MUST NOT 在重建前继续对外提供检索结果。

#### Scenario: collection 记录的模型与当前配置一致
- **WHEN** collection 元数据记录的模型名与当前 `EMBEDDING_MODEL` 一致
- **THEN** 系统正常启动并可进行检索

#### Scenario: collection 记录的模型与当前配置不一致
- **WHEN** collection 元数据记录的模型名与当前 `EMBEDDING_MODEL` 不一致
- **THEN** 系统启动失败，错误信息提示需要 drop 该 collection 并重建，MUST NOT 用旧向量继续检索

#### Scenario: 维度不同的情况被维度校验先拦截
- **WHEN** 当前配置的维度与 collection 的向量字段维度不一致
- **THEN** 系统启动失败，且失败原因是维度不匹配，MUST NOT 表现为检索结果为空或异常

### Requirement: 本地 embedding 服务可用性

本机 Ollama 服务 MUST 可达，且目标模型 MUST 已拉取到本地。当 Ollama 服务不可达或模型未安装时，系统 MUST 明确报错，MUST NOT 返回空向量或静默跳过向量化。

#### Scenario: Ollama 服务不可达
- **WHEN** 本机 Ollama 服务未启动
- **THEN** 向量化调用失败并抛出连接错误，错误信息指向本机 Ollama 地址，MUST NOT 返回长度为 0 或全零的向量

#### Scenario: 模型未拉取
- **WHEN** 本机 Ollama 服务可达但未安装 `bge-m3`
- **THEN** 向量化调用失败并提示先拉取该模型，MUST NOT 返回空向量
