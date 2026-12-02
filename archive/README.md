# 历史归档

| 原位置 | 现在的位置 |
| --- | --- |
| 根目录旧 7B、14B、v2、v8 模型目录 | models/，保留原目录名及 checkpoint |
| moon_training_build（历史发布、DPO、旧审核与过程日志） | datasets/previous-builds/ |
| old、data/root_corpus、output_dialogues | datasets/old/、datasets/root_corpus/、datasets/ocr-dialogues/ |
| scripts/training（含搬迁前的 14btrain.py）、txtfile 中的三个处理脚本 | scripts/training/、scripts/text/ |
| 旧版数据构建与审计工具 | 原工作区的 archive/tools/ 仅本机保留（含个人测试对话，不随 Git 分发）；现役工具见 [training/curation](../training/curation/)。 |
| packages、_system_artifacts | packages/、system-artifacts/ |

四份 v12 重建仍在用的 v10/v11 输入保存在项目的 data/training/v12/baseline/；当前编辑稿、台账和进度在同级 editorial/。现役 v11 模型位于项目的 models/adapters/。

归档中的脚本和训练配置保留原貌，部分硬编码路径属于旧布局。查当时怎么训练可直接阅读；要重跑旧数据，请显式给新入口传入 --dataset 和独立的 --output-dir，不要在归档里输出。完整迁移映射见 [迁移清单](../scripts/maintenance/migrate-layout.ps1)。
