# Lint and simulation for the custom RTL; outputs go to build/sim

SHELL := /bin/bash
.SHELLFLAGS := -eo pipefail -c

SIM_BUILD ?= $(abspath ../../build/sim)

AXIL := common/axil_slave_if.v
RM_COMMON := rm_common/rm_ctrl.v $(AXIL)
NULL_V1 := null_v1/null_v1.v $(RM_COMMON)
SHELL_RTL := shell/shell_ctrl.v shell/rm_decoupler.v shell/ingress_gate.v shell/egress_gate.v
LINT := verilator --lint-only -Wall -Wno-DECLFILENAME

.PHONY: sim lint sim-null_v1 sim-shell

sim: lint sim-null_v1 sim-shell

lint:
	$(LINT) --top-module null_v1 $(NULL_V1)
	$(LINT) --top-module shell_ctrl shell/shell_ctrl.v $(AXIL)
	$(LINT) --top-module rm_decoupler shell/rm_decoupler.v $(AXIL)
	$(LINT) --top-module ingress_gate shell/ingress_gate.v
	$(LINT) --top-module egress_gate shell/egress_gate.v

# a run that ends without printing PASS is a failure
sim-null_v1:
	mkdir -p $(SIM_BUILD)
	iverilog -g2012 -Wall -o $(SIM_BUILD)/null_v1_tb.vvp null_v1/tb/null_v1_tb.sv $(NULL_V1)
	vvp -n $(SIM_BUILD)/null_v1_tb.vvp | tee $(SIM_BUILD)/null_v1_tb.log
	grep -qx PASS $(SIM_BUILD)/null_v1_tb.log

sim-shell:
	mkdir -p $(SIM_BUILD)
	iverilog -g2012 -Wall -o $(SIM_BUILD)/shell_tb.vvp shell/tb/shell_tb.sv \
		common/tb/axil_master_bfm.sv $(SHELL_RTL) $(NULL_V1)
	vvp -n $(SIM_BUILD)/shell_tb.vvp | tee $(SIM_BUILD)/shell_tb.log
	grep -qx PASS $(SIM_BUILD)/shell_tb.log
