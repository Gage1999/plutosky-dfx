###############################################################################
## Static shell for the reconfigurable partition: sample tee and clock
## crossing, stream gates, decoupler, egress DMA, build ID and the RM cell
## The RM cell holds a placeholder; the DFX flow reads the real module into it
## A second shell and DMA of the same kind hold the always-on spectrum
###############################################################################

source $ad_hdl_dir/projects/scripts/adi_pd.tcl

set shell_ip_dir [file normalize [file join [pwd] ../ip]]

# module references resolve against the project's sources, and ADI adds the
# project files only after this script has run
add_files -norecurse -fileset sources_1 [list \
  "$shell_ip_dir/common/axil_slave_if.v" \
  "$shell_ip_dir/shell/shell_ctrl.v" \
  "$shell_ip_dir/shell/rm_decoupler.v" \
  "$shell_ip_dir/shell/ingress_gate.v" \
  "$shell_ip_dir/shell/egress_gate.v" \
  "$shell_ip_dir/shell/shell_top.v" \
  "$shell_ip_dir/shell/ingress_cdc.v" \
  "$shell_ip_dir/shell/rm_slot.v" \
  "$shell_ip_dir/shell/spectrum_static.v" \
  "$shell_ip_dir/spectrum_v1/spectrum_v1.v" \
  "$shell_ip_dir/spectrum_v1/spectrum_v1_rom.v" \
  "$shell_ip_dir/common/sdp_ram.v" \
  "$shell_ip_dir/rm_common/rm_ctrl.v" \
  "$shell_ip_dir/capture/capture_counters.v" ]
update_compile_order -fileset sources_1

## Connects one AXI4-Lite slave interface of a cell to the GP0 interconnect
## and maps it at address. ad_cpu_interconnect names the segment after the
## cell alone, so it cannot map a second interface of the same cell
proc shell_cpu_interconnect {address cell intf} {

  set interconnect [get_bd_cells axi_gp0_interconnect]
  set index [get_property CONFIG.NUM_MI $interconnect]
  set port [format "M%02d" $index]

  set_property CONFIG.NUM_MI [expr $index + 1] $interconnect
  ad_connect sys_cpu_clk axi_gp0_interconnect/${port}_ACLK
  ad_connect sys_cpu_resetn axi_gp0_interconnect/${port}_ARESETN
  ad_connect axi_gp0_interconnect/${port}_AXI $cell/$intf

  set segment [get_bd_addr_segs -of_objects [get_bd_intf_pins $cell/$intf]]
  create_bd_addr_seg -range [get_property range $segment] -offset $address \
    [get_bd_addr_spaces sys_ps7/Data] $segment "SEG_${cell}_${intf}"
}

## Creates a DMA that takes whole frames from a shell's egress gate and
## writes them to memory
proc shell_egress_dma {name shell} {

  ad_ip_instance axi_dmac $name
  ad_ip_parameter $name CONFIG.DMA_TYPE_SRC 1
  ad_ip_parameter $name CONFIG.DMA_TYPE_DEST 0
  ad_ip_parameter $name CONFIG.CYCLIC 0
  ad_ip_parameter $name CONFIG.SYNC_TRANSFER_START 0
  ad_ip_parameter $name CONFIG.AXI_SLICE_SRC 0
  ad_ip_parameter $name CONFIG.AXI_SLICE_DEST 0
  ad_ip_parameter $name CONFIG.DMA_2D_TRANSFER 0
  ad_ip_parameter $name CONFIG.DMA_SG_TRANSFER 0
  ad_ip_parameter $name CONFIG.DMA_DATA_WIDTH_SRC 64
  ad_ip_parameter $name CONFIG.DMA_DATA_WIDTH_DEST 64

  ad_connect sys_cpu_clk $name/s_axis_aclk
  ad_connect $shell/m_axis_dma $name/s_axis
  ad_connect sys_cpu_resetn $name/m_dest_axi_aresetn
}

## Writes the system ID ROM contents with ADI's generator, stamped with the
## commit time instead of the wall clock so the bitstream depends only on the
## source
proc shell_sysid_init_file {} {

  set commit_time [exec git log -1 --format=%ct]

  rename ::clock ::shell_wall_clock
  proc ::clock {args} "return $commit_time"
  set failed [catch {sysid_gen_sys_init_file} message]
  rename ::clock {}
  rename ::shell_wall_clock ::clock

  if {$failed} {
    error $message
  }

  # the identity this static build reports, for the DFX manifest
  set clean [expr {[exec git status --porcelain] eq "" ? "true" : "false"}]
  set id_file [open "static_build_id.json" w]
  puts $id_file "{\"commit\": \"[exec git rev-parse HEAD]\", \"clean\": $clean, \"commit_time\": $commit_time}"
  close $id_file
}

# sample tee: a second reader on the ADC FIFO output, ahead of the IIO packer

create_bd_cell -type module -reference ingress_cdc rm_ingress_cdc

ad_connect util_ad9361_divclk/clk_out rm_ingress_cdc/adc_clk
ad_connect util_ad9361_divclk_reset/peripheral_reset rm_ingress_cdc/adc_rst
ad_connect util_ad9361_adc_fifo/dout_valid_0 rm_ingress_cdc/adc_strobe
ad_connect util_ad9361_adc_fifo/dout_data_0 rm_ingress_cdc/adc_i0
ad_connect util_ad9361_adc_fifo/dout_data_1 rm_ingress_cdc/adc_q0
ad_connect util_ad9361_adc_fifo/dout_data_2 rm_ingress_cdc/adc_i1
ad_connect util_ad9361_adc_fifo/dout_data_3 rm_ingress_cdc/adc_q1
ad_connect $sys_cpu_clk rm_ingress_cdc/clk

# shell: registers, decoupler and both gates

create_bd_cell -type module -reference shell_top rm_shell

ad_connect $sys_cpu_clk rm_shell/clk
ad_connect $sys_cpu_resetn rm_shell/resetn
# by pin, not as an interface: a stream interface takes one reader, and a pin
# tapped off a connected interface is silently cut from it and tied to 0
ad_connect rm_ingress_cdc/m_axis_tdata rm_shell/s_axis_adc_tdata
ad_connect rm_ingress_cdc/m_axis_tvalid rm_shell/s_axis_adc_tvalid
ad_connect rm_ingress_cdc/m_lost rm_shell/adc_lost

# reconfigurable partition: every connection to this cell comes from rm_shell,
# apart from the clock

create_bd_cell -type module -reference rm_slot rm

ad_connect $sys_cpu_clk rm/rm_clk
ad_connect rm_shell/rm_resetn rm/rm_resetn
ad_connect rm_shell/m_axil_rm rm/s_axil
ad_connect rm_shell/m_axis_rm rm/s_axis
ad_connect rm/m_axis rm_shell/s_axis_rm
ad_connect rm/irq rm_shell/rm_irq

assign_bd_address -offset 0x00000000 -range 0x00010000 \
  -target_address_space [get_bd_addr_spaces rm_shell/m_axil_rm] \
  [get_bd_addr_segs rm/s_axil/reg0]

# egress dma: the gate sends whole frames and drives tlast itself

shell_egress_dma axi_rm_egress_dma rm_shell

# always-on spectrum: a shell of its own around a fixed module, so it can be
# reset and stalled without touching the partition's stream

create_bd_cell -type module -reference shell_top spectrum_shell

ad_connect $sys_cpu_clk spectrum_shell/clk
ad_connect $sys_cpu_resetn spectrum_shell/resetn
ad_connect rm_ingress_cdc/m_axis_tdata spectrum_shell/s_axis_adc_tdata
ad_connect rm_ingress_cdc/m_axis_tvalid spectrum_shell/s_axis_adc_tvalid
ad_connect rm_ingress_cdc/m_lost spectrum_shell/adc_lost

create_bd_cell -type module -reference spectrum_static static_spectrum
set_property CONFIG.BUILD_ID "0x[exec git rev-parse --short=8 HEAD]" [get_bd_cells static_spectrum]

ad_connect $sys_cpu_clk static_spectrum/rm_clk
ad_connect spectrum_shell/rm_resetn static_spectrum/rm_resetn
ad_connect spectrum_shell/m_axil_rm static_spectrum/s_axil
ad_connect spectrum_shell/m_axis_rm static_spectrum/s_axis
ad_connect static_spectrum/m_axis spectrum_shell/s_axis_rm
ad_connect static_spectrum/irq spectrum_shell/rm_irq

assign_bd_address -offset 0x00000000 -range 0x00010000 \
  -target_address_space [get_bd_addr_spaces spectrum_shell/m_axil_rm] \
  [get_bd_addr_segs static_spectrum/s_axil/reg0]

shell_egress_dma axi_spectrum_dma spectrum_shell

# capture counters: watch the IIO capture DMA's input, so a recording can place and explain any
# samples it refused.  BACKLOG_BURSTS is that DMA's FIFO_SIZE, its default of 8

create_bd_cell -type module -reference capture_counters capture_counters
set_property CONFIG.BACKLOG_BURSTS 8 [get_bd_cells capture_counters]

ad_connect util_ad9361_divclk/clk_out capture_counters/dma_clk
ad_connect util_ad9361_divclk_reset/peripheral_aresetn capture_counters/dma_resetn
ad_connect util_ad9361_adc_pack/packed_fifo_wr_en capture_counters/beat_offered
ad_connect axi_ad9361_adc_dma/fifo_wr_overflow capture_counters/beat_refused
ad_connect axi_ad9361_adc_dma/fifo_wr_xfer_req capture_counters/dma_busy
ad_connect axi_ad9361_adc_dma/dest_diag_level_bursts capture_counters/dma_burst_level
ad_connect $sys_cpu_clk capture_counters/clk
ad_connect $sys_cpu_resetn capture_counters/resetn

# system id

ad_ip_instance axi_sysid axi_sysid_0
ad_ip_instance sysid_rom rom_sys_0

ad_ip_parameter axi_sysid_0 CONFIG.ROM_ADDR_BITS 9
ad_ip_parameter rom_sys_0 CONFIG.ROM_ADDR_BITS 9
ad_ip_parameter rom_sys_0 CONFIG.PATH_TO_FILE "[pwd]/mem_init_sys.txt"

ad_connect axi_sysid_0/rom_addr rom_sys_0/rom_addr
ad_connect axi_sysid_0/sys_rom_data rom_sys_0/rom_data
ad_connect $sys_cpu_clk rom_sys_0/clk

shell_sysid_init_file

# interconnects

shell_cpu_interconnect 0x44A00000 rm_shell s_axil_shell
shell_cpu_interconnect 0x44A10000 rm_shell s_axil_bridge
shell_cpu_interconnect 0x44A20000 rm_shell s_axil_window
ad_cpu_interconnect 0x45000000 axi_sysid_0
ad_cpu_interconnect 0x7C440000 axi_rm_egress_dma
# the spectrum shell's bridge register stays unconnected: nothing reconfigures that slot
shell_cpu_interconnect 0x44A30000 spectrum_shell s_axil_shell
shell_cpu_interconnect 0x44A40000 spectrum_shell s_axil_window
ad_cpu_interconnect 0x7C460000 axi_spectrum_dma
shell_cpu_interconnect 0x44A50000 capture_counters s_axil

# HP0 is otherwise unused, so egress frames never queue behind IIO capture
ad_mem_hp0_interconnect $sys_cpu_clk sys_ps7/S_AXI_HP0
ad_mem_hp0_interconnect $sys_cpu_clk axi_rm_egress_dma/m_dest_axi

# HP3 for the spectrum alone, so its rows never queue behind a decoder's frames
ad_mem_hp3_interconnect $sys_cpu_clk sys_ps7/S_AXI_HP3
ad_mem_hp3_interconnect $sys_cpu_clk axi_spectrum_dma/m_dest_axi

# interrupts

ad_cpu_interrupt ps-11 mb-11 axi_rm_egress_dma/irq
ad_cpu_interrupt ps-10 mb-10 rm_shell/irq_shell
ad_cpu_interrupt ps-9 mb-9 rm_shell/irq_rm
ad_cpu_interrupt ps-8 mb-8 axi_spectrum_dma/irq
