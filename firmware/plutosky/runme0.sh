# Autostart. The PlutoSky firmware runs this file when it mounts the drive:
# when the drive is plugged in, and at power-up if it is already in. It
# starts the recording with record_usb.sh, which must be beside it together
# with plutoddc, radio_setup.sh and ad9361_fir.ftr, all in the top directory
# of the drive. To switch autostart off, delete or rename this file.
#
# What happened at the last start is in autostart.log on the drive.

GAIN=40         # RF gain, dB
STATION=B       # station name written to meta.json
DURATION=0      # seconds to record; 0: until the power goes or the drive is full

# When the recording ends by itself (DURATION is up, or a problem), the drive
# is unmounted and the status LED stops blinking fast: steady means it ended
# as asked, a slow blink that it ended with a problem. See record_usb.sh.

# The firmware reads this file into its own shell (as "$i") and waits for
# it, so the work is done in the background.
AUTOSTART_DIR=$(dirname "$i")
(
    # At power-up the drive is mounted early. Wait until the firmware has
    # finished starting, which is when init starts the login prompt.
    n=0
    while ! pidof getty > /dev/null && [ $n -lt 120 ]; do
        sleep 1
        n=$((n + 1))
    done
    sleep 2
    echo "autostart after $(cut -d' ' -f1 /proc/uptime) s of uptime"
    sh "$AUTOSTART_DIR/record_usb.sh" start "$GAIN" "$STATION" "$DURATION"
    echo "record_usb.sh start returned $?"
    # only if the drive is still there: a start that failed has unmounted it
    if mountpoint -q "$AUTOSTART_DIR"; then
        cat /tmp/autostart.log > "$AUTOSTART_DIR/autostart.log"
        sync
    fi
) > /tmp/autostart.log 2>&1 < /dev/null &
