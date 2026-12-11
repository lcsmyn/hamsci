#! /bin/sh
# The SD card's top-level start.sh on the TRX-Duo: install as
# /media/mmcblk0p1/start.sh. Pavel Demin's image runs that file at the end
# of every boot (/etc/local.d/apps.start). To switch autostart off, delete
# or rename it.

/media/mmcblk0p1/apps/hamsci_rec/start.sh
