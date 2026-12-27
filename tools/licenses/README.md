# GPR 2.2.0 Windows 发行版许可说明

程序及依赖沿用各自的许可。发行目录中的 `LICENSE`、`NOTICE.md` 和
`docs/third_party.md` 来自本项目。构建时从运行该构建的 Python 读取
`LICENSE.txt`，从安装的包提取许可原文，并将包版本写入 `versions.txt`。
Python 的许可文件也包含此 Windows 运行时的 Tcl/Tk 和微软运行库声明。

此目录保留以下补充声明，构建时无需联网。

- `pyserial-3.5.txt` 取自 [pySerial 3.5 源码发行包](https://pypi.org/project/pyserial/3.5/#files) 的 `LICENSE.txt`。源码包 SHA-256 为 `3c77e014170dfffbd816e6ffc205e9842efb10be9f58ec16d3e8675b4925cddb`。
- `NSIS-3.13.txt` 取自 [NSIS 3.13](https://sourceforge.net/projects/nsis/files/NSIS%203/3.13/) 的 `COPYING`，供 Windows 安装包使用。
- [Expat](https://github.com/libexpat/libexpat/blob/R_2_8_3/expat/COPYING)、[libffi](https://github.com/libffi/libffi/blob/master/LICENSE)、[OpenSSL](https://github.com/openssl/openssl/blob/master/LICENSE.txt) 及 [zlib](https://github.com/madler/zlib/blob/develop/LICENSE) 的许可文本取自本地对应库的发行版。
- 仅在打包 lxml 时附加 [libxml2](https://github.com/GNOME/libxml2/blob/v2.11.9/Copyright)、[libxslt](https://github.com/GNOME/libxslt/blob/v1.1.39/Copyright) 和 [ElementTree](https://github.com/lxml/lxml/blob/lxml-6.0.2/doc/licenses/elementtree.txt) 许可。

更新 Python、原生依赖或安装器版本时，请核对本目录所附的许可和上游变更。
