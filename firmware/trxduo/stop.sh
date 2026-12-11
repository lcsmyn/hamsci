#! /bin/sh
# Stop the TRX-Duo recorder and its watcher cleanly, and unmount the drive.
#
# Install as /media/mmcblk0p1/apps/hamsci_rec/stop.sh. The image runs every
# application's stop.sh before it starts another one, so starting anything
# from the board's web page ends the recording properly first. By hand:
#
#   /media/mmcblk0p1/apps/hamsci_rec/stop.sh
#
# Afterwards the drive can be removed and the two LEDs are off. Recording
# stays off until the next power-up, or until start.sh is run again.

MNT=/media/usb
PIDFILE=/tmp/hamsci_watch.pid

if [ -f $PIDFILE ] || pidof trxrec > /dev/null; then
    touch /tmp/hamsci_rec.stop          # tells the watcher to finish after this recording
    pidof trxrec > /dev/null && killall -TERM trxrec
    # the watcher copies its logs to the drive and unmounts it; wait for it
    n=0
    while [ -f $PIDFILE ] && kill -0 "$(cat $PIDFILE)" 2>/dev/null && [ $n -lt 90 ]; do sleep 1; n=$((n + 1)); done
    if [ -f $PIDFILE ]; then
        kill "$(cat $PIDFILE)" 2>/dev/null
        rm -f $PIDFILE
    fi
    pidof trxrec > /dev/null && killall -KILL trxrec
fi
if grep -q " $MNT " /proc/mounts; then
    sync
    umount $MNT
fi
# The watcher puts the LEDs out as it finishes. If it was killed instead,
# its blinking loop is still there: end it and put them out here.
if [ -f /tmp/hamsci_led.pid ]; then
    kill "$(cat /tmp/hamsci_led.pid)" 2>/dev/null
    rm -f /tmp/hamsci_led.pid
    sleep 2
fi
for v in $(cat /tmp/hamsci_led.pins 2>/dev/null); do echo 0 > "$v"; done
exit 0
