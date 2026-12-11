#! /bin/sh
# Record to a USB drive whenever one is plugged into the TRX-Duo.
#
# For the red-pitaya-notes image built for the TRX-Duo
# (github.com/fventuri/red-pitaya-notes, branch TRX-duo). Install on the SD
# card as /media/mmcblk0p1/apps/hamsci_rec/ with trxrec, watch.sh and
# stop.sh beside this file; the card's top-level start.sh (sd_start.sh
# here) runs this at every boot. No computer is needed after that.
#
# What it does: stops any other application, loads the receiver's design
# (sdr_receiver_trx_duo.bit) and starts watch.sh, which waits for a drive.
# Each time a drive is plugged in (or is in at power-up) a new recording
# starts in data/run_NNNN_trx on it. See watch.sh for when it ends.
#
# The drive: FAT32 or ext4 (the image has no exFAT). The largest partition
# is used. ext4 survives a power cut or a pull without a file-system check.
#
# Starting any other application from the board's web page stops the
# recording cleanly first (stop.sh), and recording then stays off until the
# next power-up or until this script is run again.
#
# What happened: /tmp/hamsci_rec.log on the board, copied to autostart.log
# on the drive. The two green LEDs beside the USB port show the state; see
# watch.sh.

GAIN=1048576    # file value per unit of the FPGA's float output
STATION=A       # station name written to meta.json
INPUT=1         # ADC input, 1 or 2
DURATION=0      # seconds per recording; 0: until stopped, the drive is pulled or full, or the power goes

apps_dir=/media/mmcblk0p1/apps
stock=$apps_dir/sdr_receiver_trx_duo
here=$(cd "$(dirname "$0")" && pwd)
LOG=/tmp/hamsci_rec.log

# Appending, as the watcher does: an earlier watcher may still write its last
# line while this runs, and two writers must not overwrite each other.
: > $LOG
(
    echo "$(cut -d' ' -f1 /proc/uptime) start.sh from $here"
    # As in the image's own start scripts: after one of the HPSDR2 receivers
    # has run, loading another design hangs the board until it is rebooted.
    if [ -f /tmp/needs-reboot ]; then
        echo "an ACP/DMA design was loaded this boot; reboot before recording"
        exit 1
    fi
    for f in trxrec watch.sh stop.sh; do
        [ -f "$here/$f" ] || { echo "$here/$f is missing"; exit 1; }
    done
    sh "$here/stop.sh"                  # an earlier watcher or recording of ours
    . $apps_dir/stop.sh                 # every installed application's stop.sh
    rm -f /tmp/hamsci_rec.stop

    cat $stock/sdr_receiver_trx_duo.bit > /dev/xdevcfg || { echo "could not load sdr_receiver_trx_duo.bit"; exit 1; }

    # Run from RAM, so that the SD card can be remounted while recording.
    cp "$here/trxrec" /tmp/trxrec && cp "$here/watch.sh" /tmp/hamsci_watch.sh && chmod +x /tmp/trxrec || exit 1
    GAIN=$GAIN STATION=$STATION INPUT=$INPUT DURATION=$DURATION setsid sh /tmp/hamsci_watch.sh >> $LOG 2>&1 < /dev/null &
    echo "watching for a drive"
) >> $LOG 2>&1 < /dev/null
