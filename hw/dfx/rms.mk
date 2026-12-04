# Reconfigurable modules the DFX flow can build: top module name and sources per RM
# STATIC_RM is implemented with the static design and is in the boot bitstream
STATIC_RM := null_v1

RM_null_v1_SOURCES := hw/ip/null_v1/null_v1.v hw/ip/rm_common/rm_ctrl.v hw/ip/common/axil_slave_if.v
RM_spectrum_v1_SOURCES := hw/ip/spectrum_v1/spectrum_v1.v hw/ip/spectrum_v1/spectrum_v1_rom.v hw/ip/common/sdp_ram.v \
	hw/ip/rm_common/rm_ctrl.v hw/ip/common/axil_slave_if.v
RM_fm_v1_SOURCES := hw/ip/fm_v1/fm_v1.v hw/ip/fm_v1/fm_v1_rom.v hw/ip/common/sdp_ram.v \
	hw/ip/rm_common/rm_ctrl.v hw/ip/common/axil_slave_if.v

# every module with a source list above
ALL_RMS := $(sort $(patsubst RM_%_SOURCES,%,$(filter RM_%_SOURCES,$(.VARIABLES))))
