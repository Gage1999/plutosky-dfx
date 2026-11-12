###############################################################################
## PlutoSky block design: PlutoSky carrier plus the ADI fmcomms2 AD9361 datapath
## The vendor design this board ships with is fmcomms2/zc702 retargeted, so the
## datapath is reused unchanged and only the carrier is board specific
###############################################################################

source system_ps_bd.tcl
source system_datapath_bd.tcl
source system_shell_bd.tcl

# 0 selects axi_ad9361_lvds_if, 1 would select the CMOS interface: this board is LVDS
ad_ip_parameter axi_ad9361 CONFIG.CMOS_OR_LVDS_N 0

# The fitted AD9363 is 2R2T. Setting MODE_1R1T 1 would halve the channel count to AD9364 behavior
ad_ip_parameter axi_ad9361 CONFIG.MODE_1R1T 0

# Receive capture delay measured for this board's trace lengths, from the vendor handoff
ad_ip_parameter axi_ad9361 CONFIG.ADC_INIT_DELAY 23
