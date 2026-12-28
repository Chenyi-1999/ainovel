# 纸间 v1.0.0 镜像安装

面向全新 Linux amd64 主机，使用 Docker Engine、Docker Compose v2.24.4 或更新版、Python 3.9+、unzip 和 GNU coreutils。下列命令在有 Docker 权限的 root 终端执行。镜像包内为前端、API 与写作进程使用的两个应用镜像，运行代码来自 `e4f1d8d`。首次启动还需从 Docker Hub 下载固定摘要的 pgvector/pgvector:pg17 和 redis:7.4-alpine，或由管理员预先准备这两个镜像。

## 全新安装

从同一平台的 v1.0.0 发行页下载以下四个文件到一个新建的空目录。进入目录执行命令前，核对发行说明中的 SHA256SUMS 摘要。

- `ainovel-v1.0.0-linux-amd64.tar.gz`
- `ainovel-v1.0.0-deploy.zip`
- `compose.yaml`
- `SHA256SUMS`

```sh
set -eu
umask 077
sha256sum SHA256SUMS
sha256sum -c SHA256SUMS
test ! -e instance
test -z "$(docker ps -aq --filter label=com.docker.compose.project=ainovel-release)"
test -z "$(docker volume ls -q --filter label=com.docker.compose.project=ainovel-release)"
unzip -q ainovel-v1.0.0-deploy.zip -d instance
cmp compose.yaml instance/compose.yaml
docker image load -i ainovel-v1.0.0-linux-amd64.tar.gz
cd instance
install -d -m 700 .secrets
install -d -m 700 -o 1000 -g 1000 .secrets/provider
python3 -c 'import getpass; print(getpass.getpass("工作台登录密码（至少 16 位） "))' | python3 scripts/setup_env.py --web-provider --password-stdin
docker compose -p ainovel-release -f compose.yaml up -d --no-build --wait --wait-timeout 180
docker compose -p ainovel-release -f compose.yaml ps
```

使用唯一的工作台密码，妥善保存。默认只监听服务器 `127.0.0.1:18110`。端口已占用时，先在 `instance/.env` 修改 `APP_PORT`，再启动，并相应修改 SSH 转发的目标端口。若服务器已有同名项目或卷，请勿复用上面的新装步骤。升级前先暂停任务，备份数据库、配置和模型目录，确认迁移及恢复路径，参照对应版本源码中的升级说明。不要删除数据卷。

## 登录与试写

在自己的电脑上将下方的 `your-server` 替换为实际 SSH 别名或 `用户名@主机`，运行后保持连接。

```sh
ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:18110:127.0.0.1:18110 your-server
```

访问 <http://127.0.0.1:18110/>，用安装时的密码登录。在「模型设置」中保存自己的新密钥和模型。测试和写作可能产生费用，建议先设置预算并试写一章。详见 [长篇自动写作](docs/LONGFORM.md)。

镜像没有预置 API 密钥、小说、私有提示词包或登录密码。请保护 `.env`、`.secrets/provider` 和数据卷，模型密钥在服务器受限文件内以明文存储。不要把容器的信任端口直连公网。再次启动时，在 `instance` 中用同一项目名执行上面的 `up` 命令即可。
