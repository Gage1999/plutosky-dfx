# PlutoSky package pins and radio interface timing; each line ends with the net name in the board schematic
# bank 34 is supplied with 1.8 V but must keep 2.5 V standards here
# it has no 1.8 V LVDS output, and one bank cannot mix the two

# receive: clock, frame and data pairs
set_property -dict {PACKAGE_PIN U18 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_clk_in_p}] ;# DATA_CLK_P
set_property -dict {PACKAGE_PIN U19 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_clk_in_n}] ;# DATA_CLK_N
set_property -dict {PACKAGE_PIN Y16 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_frame_in_p}] ;# RX_FRAME_P
set_property -dict {PACKAGE_PIN Y17 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_frame_in_n}] ;# RX_FRAME_N
set_property -dict {PACKAGE_PIN Y18 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_p[0]}] ;# RX_D0_P
set_property -dict {PACKAGE_PIN Y19 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_n[0]}] ;# RX_D0_N
set_property -dict {PACKAGE_PIN T16 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_p[1]}] ;# RX_D1_P
set_property -dict {PACKAGE_PIN U17 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_n[1]}] ;# RX_D1_N
set_property -dict {PACKAGE_PIN V20 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_p[2]}] ;# RX_D2_P
set_property -dict {PACKAGE_PIN W20 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_n[2]}] ;# RX_D2_N
set_property -dict {PACKAGE_PIN T17 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_p[3]}] ;# RX_D3_P
set_property -dict {PACKAGE_PIN R18 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_n[3]}] ;# RX_D3_N
set_property -dict {PACKAGE_PIN T20 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_p[4]}] ;# RX_D4_P
set_property -dict {PACKAGE_PIN U20 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_n[4]}] ;# RX_D4_N
set_property -dict {PACKAGE_PIN W18 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_p[5]}] ;# RX_D5_P
set_property -dict {PACKAGE_PIN W19 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_n[5]}] ;# RX_D5_N

# transmit: clock, frame and data pairs
set_property -dict {PACKAGE_PIN U14 IOSTANDARD LVDS_25} [get_ports {tx_clk_out_p}] ;# FB_CLK_P
set_property -dict {PACKAGE_PIN U15 IOSTANDARD LVDS_25} [get_ports {tx_clk_out_n}] ;# FB_CLK_N
set_property -dict {PACKAGE_PIN V16 IOSTANDARD LVDS_25} [get_ports {tx_frame_out_p}] ;# TX_FRAME_P
set_property -dict {PACKAGE_PIN W16 IOSTANDARD LVDS_25} [get_ports {tx_frame_out_n}] ;# TX_FRAME_N
set_property -dict {PACKAGE_PIN V15 IOSTANDARD LVDS_25} [get_ports {tx_data_out_p[0]}] ;# TX_D0_P
set_property -dict {PACKAGE_PIN W15 IOSTANDARD LVDS_25} [get_ports {tx_data_out_n[0]}] ;# TX_D0_N
set_property -dict {PACKAGE_PIN V12 IOSTANDARD LVDS_25} [get_ports {tx_data_out_p[1]}] ;# TX_D1_P
set_property -dict {PACKAGE_PIN W13 IOSTANDARD LVDS_25} [get_ports {tx_data_out_n[1]}] ;# TX_D1_N
set_property -dict {PACKAGE_PIN W14 IOSTANDARD LVDS_25} [get_ports {tx_data_out_p[2]}] ;# TX_D2_P
set_property -dict {PACKAGE_PIN Y14 IOSTANDARD LVDS_25} [get_ports {tx_data_out_n[2]}] ;# TX_D2_N
set_property -dict {PACKAGE_PIN T12 IOSTANDARD LVDS_25} [get_ports {tx_data_out_p[3]}] ;# TX_D3_P
set_property -dict {PACKAGE_PIN U12 IOSTANDARD LVDS_25} [get_ports {tx_data_out_n[3]}] ;# TX_D3_N
set_property -dict {PACKAGE_PIN T11 IOSTANDARD LVDS_25} [get_ports {tx_data_out_p[4]}] ;# TX_D4_P
set_property -dict {PACKAGE_PIN T10 IOSTANDARD LVDS_25} [get_ports {tx_data_out_n[4]}] ;# TX_D4_N
set_property -dict {PACKAGE_PIN U13 IOSTANDARD LVDS_25} [get_ports {tx_data_out_p[5]}] ;# TX_D5_P
set_property -dict {PACKAGE_PIN V13 IOSTANDARD LVDS_25} [get_ports {tx_data_out_n[5]}] ;# TX_D5_N

# SPI, with the select pulled up as in ADI's designs
set_property -dict {PACKAGE_PIN R17 IOSTANDARD LVCMOS25 PULLTYPE PULLUP} [get_ports {spi_csn}] ;# SPI_CS
set_property -dict {PACKAGE_PIN V18 IOSTANDARD LVCMOS25} [get_ports {spi_clk}] ;# SPI_CLK
set_property -dict {PACKAGE_PIN P16 IOSTANDARD LVCMOS25} [get_ports {spi_mosi}] ;# SPI_MOSI
set_property -dict {PACKAGE_PIN V17 IOSTANDARD LVCMOS25} [get_ports {spi_miso}] ;# SPI_MISO

# control and status
set_property -dict {PACKAGE_PIN R19 IOSTANDARD LVCMOS25} [get_ports {gpio_resetb}] ;# RF_RESET
set_property -dict {PACKAGE_PIN T15 IOSTANDARD LVCMOS25} [get_ports {enable}] ;# ENABLE
set_property -dict {PACKAGE_PIN P18 IOSTANDARD LVCMOS25} [get_ports {txnrx}] ;# TXNRX
set_property -dict {PACKAGE_PIN P20 IOSTANDARD LVCMOS25} [get_ports {gpio_en_agc}] ;# EN_AGC
set_property -dict {PACKAGE_PIN T19 IOSTANDARD LVCMOS25} [get_ports {gpio_sync}] ;# SYNC
set_property -dict {PACKAGE_PIN J19 IOSTANDARD LVCMOS25} [get_ports {gpio_ctl[0]}] ;# CTRL_IN0
set_property -dict {PACKAGE_PIN K14 IOSTANDARD LVCMOS25} [get_ports {gpio_ctl[1]}] ;# CTRL_IN1
set_property -dict {PACKAGE_PIN R14 IOSTANDARD LVCMOS25} [get_ports {gpio_ctl[2]}] ;# CTRL_IN2
set_property -dict {PACKAGE_PIN J20 IOSTANDARD LVCMOS25} [get_ports {gpio_ctl[3]}] ;# CTRL_IN3
set_property -dict {PACKAGE_PIN L20 IOSTANDARD LVCMOS25} [get_ports {gpio_status[0]}] ;# CTRL_OUT0
set_property -dict {PACKAGE_PIN L19 IOSTANDARD LVCMOS25} [get_ports {gpio_status[1]}] ;# CTRL_OUT1
set_property -dict {PACKAGE_PIN K19 IOSTANDARD LVCMOS25} [get_ports {gpio_status[2]}] ;# CTRL_OUT2
set_property -dict {PACKAGE_PIN T14 IOSTANDARD LVCMOS25} [get_ports {gpio_status[3]}] ;# CTRL_OUT3
set_property -dict {PACKAGE_PIN P15 IOSTANDARD LVCMOS25} [get_ports {gpio_status[4]}] ;# CTRL_OUT4
set_property -dict {PACKAGE_PIN M20 IOSTANDARD LVCMOS25} [get_ports {gpio_status[5]}] ;# CTRL_OUT5
set_property -dict {PACKAGE_PIN M19 IOSTANDARD LVCMOS25} [get_ports {gpio_status[6]}] ;# CTRL_OUT6
set_property -dict {PACKAGE_PIN N20 IOSTANDARD LVCMOS25} [get_ports {gpio_status[7]}] ;# CTRL_OUT7

# 245.76 MHz at 61.44 MSPS in 2R2T, constrained as 250 MHz
create_clock -name rx_clk -period 4.000 [get_ports rx_clk_in_p]
