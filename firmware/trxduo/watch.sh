#! /bin/sh
# The watcher of the TRX-Duo recorder: started by start.sh, runs until
# stop.sh. Not for use by hand. Settings come from start.sh (GAIN, STATION,
# INPUT, DURATION).
#
# Forever:
#   wait for a USB drive; mount its largest partition at /media/usb;
#   record to data/run_NNNN_trx on it until the recorder ends;
#   unmount the drive; wait until it is taken out.
#
# The recorder ends when DURATION is up, when the drive is full (64 MB are
# left free), when the drive fails or is pulled, or at stop.sh. A drive
# that is still in after its recording ended is left alone: a new recording
# needs the drive taken out and put in again (or a power cycle).
#
# Taking the drive out. After the recording has ended the drive is
# unmounted and can simply be removed. Pulling it during a recording, like
# cutting the power, loses at most the last 10 s; a FAT32 drive is then
# marked "not properly unmounted" until a computer checks it, an ext4 drive
# puts itself right.
#
# The lights. The two green LEDs beside the USB port, led8 and led9, always
# show the same thing:
#   two short flashes and a pause      waiting for a drive
#   fast blink (5 a second)            recording
#   steady on                          the recording ended as asked (stop.sh,
#                                      or the seconds were up); drive
#                                      unmounted, safe to remove
#   slow blink (1 s on, 1 s off)       it ended by itself with a problem
#                                      (drive full, drive failed or pulled,
#                                      samples lost, ...), or the drive could
#                                      not be mounted or unmounted
#   off                                the watcher is not running: no
#                                      recording will start (before start.sh
#                                      has run, or after stop.sh)
# They are on the processor's pins MIO0 and MIO7. This image does not list
# them as LEDs, so they are driven as plain outputs, and the blinking is a
# small loop in this script.
#
# On the drive afterwards: the run's log.jsonl ends with the reason;
# recorder_messages.txt and autostart.log are copies of the board's logs.

MNT=/media/usb
ERR=/tmp/trxrec.err
LOG=/tmp/hamsci_rec.log
STOP=/tmp/hamsci_rec.stop
LEDPID=/tmp/hamsci_led.pid
LEDPINS=/tmp/hamsci_led.pins
echo $$ > /tmp/hamsci_watch.pid

# the two LED pins as outputs; their value files go to $LEDPINS for stop.sh
G=/sys/class/gpio
: > $LEDPINS
for c in $G/gpiochip*; do
    [ "$(cat $c/label 2>/dev/null)" = zynq_gpio ] || continue
    for pin in 0 7; do
        n=$(($(cat $c/base) + pin))
        [ -d $G/gpio$n ] || echo $n > $G/export 2>/dev/null
        echo out > $G/gpio$n/direction 2>/dev/null && echo $G/gpio$n/value >> $LEDPINS
    done
done
LEDS=$(cat $LEDPINS)
led_set() { for v in $LEDS; do echo $1 > $v; done; }
led_loop() { while :; do led_set 1; sleep $1; led_set 0; sleep $2; [ -n "$3" ] && { led_set 1; sleep $1; led_set 0; sleep $3; }; done; }
# led waiting | recording | safe | problem | off
led() {
    if [ -f $LEDPID ]; then
        kill "$(cat $LEDPID)" 2>/dev/null
        wait "$(cat $LEDPID)" 2>/dev/null
        rm -f $LEDPID
    fi
    case "$1" in
    waiting) led_loop 0.1 0.15 1.4 & echo $! > $LEDPID ;;
    recording) led_loop 0.1 0.1 & echo $! > $LEDPID ;;
    problem) led_loop 1 1 & echo $! > $LEDPID ;;
    safe) led_set 1 ;;
    *) led_set 0 ;;
    esac
}

log() { echo "$(cut -d' ' -f1 /proc/uptime) $*"; }
# the first USB or other SCSI disk, e.g. sda; nothing if there is none
drive() { awk '$4 ~ /^sd[a-z]$/ { print $4; exit }' /proc/partitions; }
# its largest partition (a drive formatted on a Mac has a small EFI
# partition first), or the whole drive if it has no partition table
partition() { awk -v d="$1" '$4 ~ ("^" d "[0-9]+$") && $3 > best { best = $3; p = $4 } END { print (p ? p : d) }' /proc/partitions; }
finish() { led off; rm -f /tmp/hamsci_watch.pid; log "watcher stopped"; exit 0; }
trap finish TERM INT

log "watcher started: gain $GAIN, station $STATION, input $INPUT, duration $DURATION"
led waiting
while :; do
    [ -f $STOP ] && finish
    D=$(drive)
    if [ -z "$D" ]; then sleep 2; continue; fi
    sleep 2                             # the partitions appear just after the drive
    P=$(partition "$D")
    log "drive $D found; using /dev/$P"
    mkdir -p $MNT
    if mount -o rw,noatime /dev/$P $MNT; then
        mkdir -p $MNT/data
        : > $ERR
        log "recording"
        led recording
        cp $LOG $MNT/autostart.log 2>/dev/null
        if [ "$DURATION" -gt 0 ] 2>/dev/null; then
            /tmp/trxrec -o $MNT/data -g "$GAIN" -s "$STATION" -n "$INPUT" -t "$DURATION" > /dev/null 2>> $ERR
        else
            /tmp/trxrec -o $MNT/data -g "$GAIN" -s "$STATION" -n "$INPUT" > /dev/null 2>> $ERR
        fi
        rc=$?
        RUN=$(ls -d $MNT/data/run_*_trx 2>/dev/null | tail -n 1)
        log "the recorder ended with code $rc; $RUN: $(tail -n 1 "$RUN/log.jsonl" 2>/dev/null)"
        [ $rc -ne 0 ] && log "its last message: $(tail -n 1 $ERR)"
        cp $ERR $MNT/recorder_messages.txt 2>/dev/null
        cp $LOG $MNT/autostart.log 2>/dev/null
        sync
        cd /
        if umount $MNT 2>/dev/null; then
            log "drive unmounted"
            if [ $rc -eq 0 ]; then led safe; else led problem; fi
        else
            umount -l $MNT 2>/dev/null
            log "drive unmounted (it was busy or gone)"
            led problem
        fi
    else
        log "could not mount /dev/$P"
        led problem
    fi
    [ -f $STOP ] && finish
    # not again on the same plug: wait until this drive has been taken out
    while [ -n "$(drive)" ]; do
        [ -f $STOP ] && finish
        sleep 2
    done
    log "drive removed"
    led waiting
done
