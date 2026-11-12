# Lint and simulation for the custom RTL; outputs go to build/sim

SHELL := /bin/bash
.SHELLFLAGS := -eo pipefail -c

SIM_BUILD ?= $(abspath ../../build/sim)

RM_COMMON := rm_common/rm_ctrl.v
NULL_V1 := null_v1/null_v1.v $(RM_COMMON)

.PHONY: sim lint sim-null_v1

sim: lint sim-null_v1

lint:
	verilator --lint-only -Wall -Wno-DECLFILENAME --top-module null_v1 $(NULL_V1)

# a run that ends without printing PASS is a failure
sim-null_v1:
	mkdir -p $(SIM_BUILD)
	iverilog -g2012 -Wall -o $(SIM_BUILD)/null_v1_tb.vvp null_v1/tb/null_v1_tb.sv $(NULL_V1)
	vvp -n $(SIM_BUILD)/null_v1_tb.vvp | tee $(SIM_BUILD)/null_v1_tb.log
	grep -qx PASS $(SIM_BUILD)/null_v1_tb.log
