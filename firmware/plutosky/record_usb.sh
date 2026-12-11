#!/bin/sh
# Record the five channels to a USB drive on the PlutoSky's USB2.0 port.
#
# The drive. ext4 is the better choice: after a power cut its journal puts
# the file system right at the next mount, so cutting the power is a normal
# way to stop. FAT32 also works, but a power cut leaves it marked "not
# properly unmounted" until it is checked on a computer. The firmware has no
# exFAT or NTFS. To make an ext4 drive on a Linux machine (a Mac cannot):
#
#   sudo mkfs.ext4 -L HAMSCI /dev/sdX1
#
# Put this script, plutoddc, radio_setup.sh and ad9361_fir.ftr in the top
# directory of the drive; with runme0.sh there too, the recording starts by
# itself when the drive is mounted (at power-up with the drive in; the
# board's /mnt/jffs2/autorun.sh makes the port a host). By hand, on the
# PlutoSky, with the drive mounted at /media/sda1:
#
#   sh /media/sda1/record_usb.sh start [rf_gain_db] [station] [seconds]
#   sh /tmp/record_usb.sh status
#   sh /tmp/record_usb.sh stop
#
# seconds: stop after this long (0 or nothing: until stopped, the drive is
# full, or the power goes).
#
# The recording goes to data/run_NNNN_pluto on the drive, a new run for each
# start. Files are synced every 10 s, so a power cut costs at most that.
# When the recording ends, for whatever reason, the drive is unmounted; the
# reason is the last line of the run's log.jsonl, and the recorder's own
# messages are copied to recorder_messages.txt on the drive.
#
# The yellow status LED:
#   heartbeat (two beats and a pause)  not recording, nothing has run
#   fast blink (5 a second)            recording
#   steady on                          ended as asked (stop, or the seconds
#                                      were up); drive unmounted, safe to
#                                      remove
#   slow blink (1 s on, 1 s off)       ended by itself with a problem (drive
#                                      full, samples lost, ...), or the
#                                      drive could not be unmounted
#
# After a stop the drive is unmounted; to record again, unplug it and plug
# it in again, or cycle the power.
#
# The USB2.0 port is also the port that gives a computer the serial console
# (ttyGS0) when no drive is used. With a drive in it, the console is the
# DEBUG port: ttyPS0, 115200 baud.

ME=/tmp/record_usb.sh
STATE=/tmp/record_usb.state
ERR=/tmp/plutoddc.err
LED=/sys/class/leds/led0:yellow

# Run from RAM: a shell reading this file from the drive would keep the
# drive busy, and it could not be unmounted.
if [ "$0" != "$ME" ]; then
    RECORD_USB_HOME=$(cd "$(dirname "$0")" && pwd)
    export RECORD_USB_HOME
    cp "$0" "$ME" || exit 1
    exec sh "$ME" "$@"
fi
cd /

HERE=$RECORD_USB_HOME
MNT=
OUT=
[ -z "$HERE" ] && [ -f "$STATE" ] && . "$STATE"
if [ -z "$MNT" ] && [ -n "$HERE" ] && [ -d "$HERE" ]; then
    DF=$(df -P "$HERE" | tail -n 1)
    DEV=$(echo "$DF" | awk '{ print $1 }')
    MNT=$(echo "$DF" | awk '{ print $6 }')
    OUT=$HERE/data
fi
CMD=${1:-status}

mounted() { [ -n "$MNT" ] && grep -q " $MNT " /proc/mounts; }
newest_run() { ls -d "$OUT"/run_* 2>/dev/null | tail -n 1; }

led() {
    [ -d "$LED" ] || return 0
    case "$1" in
    recording) echo timer > $LED/trigger; echo 100 > $LED/delay_on; echo 100 > $LED/delay_off ;;
    problem) echo timer > $LED/trigger; echo 1000 > $LED/delay_on; echo 1000 > $LED/delay_off ;;
    safe) echo none > $LED/trigger; echo 1 > $LED/brightness ;;
    esac
}

unmount() {
    sync
    n=0
    while mounted; do
        umount "$MNT" 2>/dev/null && break
        n=$((n + 1))
        [ $n -ge 15 ] && return 1
        sleep 1
    done
    return 0
}

case "$CMD" in
start)
    GAIN=${2:-40}
    STATION=${3:-B}
    SECONDS_TO_RUN=${4:-0}
    [ -n "$HERE" ] || { echo "start this from the copy on the drive"; exit 1; }
    TYPE=$(awk -v m="$MNT" '$2 == m { t = $3 } END { print t }' /proc/mounts)
    case "$TYPE" in
    vfat|msdos|ext2|ext3|ext4) ;;
    *) echo "$HERE is on $DEV ($TYPE), which is not a drive"; exit 1 ;;
    esac
    for f in plutoddc radio_setup.sh ad9361_fir.ftr; do
        [ -f "$HERE/$f" ] || { echo "$HERE/$f is missing"; exit 1; }
    done
    if pidof plutoddc > /dev/null; then echo "already recording"; exit 1; fi

    # The firmware mounts drives sync: every write waits for the drive. The
    # recorder syncs every 10 s itself.
    mount -o remount,async,noatime "$MNT" || echo "warning: could not remount $MNT async"

    cp "$HERE/plutoddc" /tmp/plutoddc && chmod +x /tmp/plutoddc || exit 1
    sh "$HERE/radio_setup.sh" "$HERE" "$GAIN" > /tmp/radio_setup.log 2>&1 ||
        { cat /tmp/radio_setup.log; echo "radio setup failed"; exit 1; }
    mkdir -p "$OUT" || exit 1
    echo "HERE='$HERE'; MNT='$MNT'; OUT='$OUT'" > "$STATE"

    : > "$ERR"
    setsid sh "$ME" run "$STATION" "$SECONDS_TO_RUN" > /dev/null 2>&1 < /dev/null &
    sleep 3
    cat "$ERR"
    if pidof plutoddc > /dev/null; then
        echo "recording to $(newest_run)"
    else
        echo "the recorder did not start"; exit 1
    fi
    ;;
run)
    # Not for use by hand: start runs this in the background. It lasts as
    # long as the recording, and then leaves the drive unmounted.
    STATION=$2
    SECONDS_TO_RUN=$3
    led recording
    if [ "$SECONDS_TO_RUN" -gt 0 ] 2>/dev/null; then
        /tmp/plutoddc -o "$OUT" -s "$STATION" -t "$SECONDS_TO_RUN" > /dev/null 2>> "$ERR" < /dev/null
    else
        /tmp/plutoddc -o "$OUT" -s "$STATION" > /dev/null 2>> "$ERR" < /dev/null
    fi
    rc=$?
    echo "the recorder ended with code $rc" >> "$ERR"
    cp "$ERR" "$HERE/recorder_messages.txt" 2>/dev/null
    if ! unmount; then
        echo "could not unmount $MNT: something is using it" >> "$ERR"
        led problem
    elif [ $rc -eq 0 ]; then
        led safe
    else
        led problem
    fi
    ;;
stop)
    if P=$(pidof plutoddc); then
        kill -TERM $P
        n=0
        while pidof plutoddc > /dev/null; do
            n=$((n + 1))
            [ $n -gt 60 ] && { echo "the recorder is still running after 60 s"; exit 1; }
            sleep 1
        done
        # the background part unmounts the drive; wait for it
        n=0
        while mounted && [ $n -lt 20 ]; do sleep 1; n=$((n + 1)); done
    else
        echo "not recording"
        unmount
    fi
    if mounted; then
        echo "stopped, but $MNT is still mounted: something is using it (a shell with its directory there?)"
        exit 1
    fi
    echo "stopped and unmounted; the drive can be unplugged"
    ;;
status)
    if pidof plutoddc > /dev/null; then echo "recording to $(newest_run)"; else echo "not recording"; fi
    if mounted; then
        RUN=$(newest_run)
        [ -n "$RUN" ] && tail -n 1 "$RUN/log.jsonl"
        df -h "$MNT" | tail -n 1
    else
        echo "the drive is not mounted"
    fi
    [ -s "$ERR" ] && cat "$ERR"
    ;;
*)
    echo "usage: $0 start [rf_gain_db] [station] [seconds] | stop | status"; exit 2 ;;
esac
