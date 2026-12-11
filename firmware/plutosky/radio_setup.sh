#!/bin/sh
# Volatile radio settings for the five-tone capture (lost at reboot).
P=/sys/bus/iio/devices/iio:device0
DIR=${1:-/tmp}
GAIN=${2:-40}
echo 0 > $P/in_out_voltage_filter_fir_en
cat $DIR/ad9361_fir.ftr > $P/filter_fir_config || exit 1
echo 1 > $P/in_out_voltage_filter_fir_en || exit 1
echo 20000000 > $P/in_voltage_sampling_frequency || exit 1
echo 18000000 > $P/in_voltage_rf_bandwidth
echo 137500000 > $P/out_altvoltage0_RX_LO_frequency || exit 1
echo 1 > $P/out_altvoltage1_TX_LO_powerdown
echo manual > $P/in_voltage0_gain_control_mode
echo $GAIN > $P/in_voltage0_hardwaregain
echo "rate $(cat $P/in_voltage_sampling_frequency) lo $(cat $P/out_altvoltage0_RX_LO_frequency) bw $(cat $P/in_voltage_rf_bandwidth) gain $(cat $P/in_voltage0_hardwaregain) fir $(cat $P/in_voltage_filter_fir_en)"
cat $P/rx_path_rates
cat $P/filter_fir_config
