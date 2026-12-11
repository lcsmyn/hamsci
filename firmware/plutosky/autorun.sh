# Boot hook for the PlutoSky R2: let a USB drive on the USB2.0 port be seen.
#
# Install as /mnt/jffs2/autorun.sh (the firmware reads it at the end of every
# boot; that directory is in the flash and survives a reboot). To undo,
# delete that file.
#
# Why: the USB2.0 port becomes a host only when the ID pin of its USB chip
# is grounded, and the board wires that pin to the SBU pins of the Type-C
# socket, which ordinary adapters and drives leave open. So the port stays
# a device, and a drive plugged into it is never seen.
#
# What this does, once, after the boot: if no computer has taken up the
# port as a device, make it a host. If something then appears on the bus,
# stay a host; the firmware mounts a drive and runs runme0.sh from it,
# which starts the recording. If nothing appears, go back to being a
# device, so that a computer plugged in later still gets the serial console
# and the network. The drive therefore has to be in at power-up.
#
# What happened is in /tmp/usbhost.log.

(
    ROLE=/sys/devices/soc0/amba/e0002000.usb/ci_hdrc.0/role
    UDC=/sys/class/udc/ci_hdrc.0/state
    WAIT_COMPUTER=20        # s for a computer to take up the port
    WAIT_DRIVE=15           # s for something to appear on the bus

    sleep $WAIT_COMPUTER
    state=$(cat $UDC 2>/dev/null)
    echo "after $(cut -d' ' -f1 /proc/uptime) s of uptime the port is: $state"
    if [ "$state" = configured ]; then
        echo "a computer is on the port; it stays a device"
        exit 0
    fi

    echo host > $ROLE || { echo "could not make the port a host"; exit 1; }
    n=0
    while [ $n -lt $WAIT_DRIVE ]; do
        # the root hub is usb1; anything plugged into it is 1-1
        if [ -e /sys/bus/usb/devices/1-1 ]; then
            echo "found $(cat /sys/bus/usb/devices/1-1/product 2>/dev/null) after $n s; the port stays a host"
            exit 0
        fi
        sleep 1
        n=$((n + 1))
    done
    echo "nothing on the bus after $WAIT_DRIVE s; back to a device"
    echo gadget > $ROLE
) > /tmp/usbhost.log 2>&1 < /dev/null &
