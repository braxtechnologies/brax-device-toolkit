# Built-in SP Flash package files

One folder per device. Each holds what SP Flash Tool needs to read the factory
partitions of that device, so the factory partitions backup needs no OS package:
the download agent (`download_agent/`) and the scatter file with the partition table.

| Folder | Device | Chip |
| --- | --- | --- |
| `brax3/` | BraX3 | MediaTek MT6835 |

## brax3

Copied unchanged from https://git.os-source.co/Brax3_UbuntuTouchOs/brax3_spflash_vendor
(commit `57614c1`, BSP build `alps-mp-t0.mp1.rc-V11.291.t0mp1rc.k6985v1.64_P27`,
2026-04-27). The iodéOS and Ubuntu Touch SP Flash packages carry the same download
agent, and their scatter files give the factory partitions the same offsets and sizes.

| File | SHA-256 |
| --- | --- |
| `download_agent/DA_BR.bin` | `f8fc84afc9692e4ce3ea9ad5e2b0be2aaf9d83dc0627a5066ef1e03e897b55d3` |
| `download_agent/flash.xml` | `b9327cb0e35fb952d6e5cbf622d915fdb5cab5804537a51c1f9689df2a041b09` |
| `download_agent/flash.xsd` | `1720850c300aa960611fe67ec10eb2dccf5df9fda18615e97c9abce7f9b2e058` |
| `MT6835_Android_scatter.xml` | `e5affc28f97c8cf601b2e5f6564de61af4bb41bdc4c658182e1ba5280413cf0c` |

The app checks these checksums before each backup (`BUILTIN_FILES` in
`brax_snwriter/spflash_dump.py`). When the partition table or the download agent
changes, replace the files, update the checksums here and in `BUILTIN_FILES`, and
release a new version of the app.

## brax3/restore

What a restore from a device image needs besides the backup, so that it needs no
OS package (`RESTORE_FILES` in `brax_snwriter/spflash_install.py`). Copied unchanged
from the official SP Flash packages:

| File | From | SHA-256 |
| --- | --- | --- |
| `restore/iodeos/MT6835_Android_scatter.xml` | `iode-7.10-20261127-brax3-spflash.zip` | `ce72e4febff2b80079007e22cff7a550afcc028d4dc6dcf1900eb19876617fd9` |
| `restore/ubuntu-touch/MT6835_Android_scatter.xml` | `ubuntutouchos-0.9.8-beta-20261130-brax3-spflash.zip` | `a7816bbfa136af3901795cf4c9875c983f7112684092804db56ced392e6e9d5c` |
| `restore/preloader_k6835v1_64.bin` | both packages (the same file) | `90bbfd26658ff1612a8aa3b71253f5efd5e455a9f91d59f6a894098f63ea6ff2` |

The two partition tables give every partition the same address and size; iodéOS
also reserves an `mrdump` area at the end of the storage. The empty data image is
not shipped: the restore writes 8 MiB of zeros, as the Ubuntu Touch package does,
and the OS creates its data partition on the first start.

## Licence

These files belong to MediaTek and to the makers of the phone. They are redistributed
unchanged, as they are in the official OS images, for use on this phone. The MIT
licence of this project does not cover them.
