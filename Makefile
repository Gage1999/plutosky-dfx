# PlutoSky DFX top-level build: bitstream, BOOT.bin, kernel, device tree, SD bundle
# Machine-specific settings come from .env (see .env.example); outputs go to build/

SHELL := /bin/bash
.SHELLFLAGS := -eo pipefail -c

-include .env

REPO_ROOT := $(abspath .)
BUILD := $(REPO_ROOT)/build
DOWNLOADS := $(BUILD)/downloads
ADI_HDL_DIR := $(REPO_ROOT)/third_party/adi-hdl
LINUX_SRC := $(REPO_ROOT)/third_party/adi-linux
BUILDROOT_SRC := $(REPO_ROOT)/third_party/adi-buildroot
export ADI_HDL_DIR PLUTO_HOST BACKUP_DIR SSH_PUBLIC_KEY

# empty VIVADO_SETTINGS means Vivado 2023.2 is already on PATH
VIVADO_ENV := $(if $(VIVADO_SETTINGS),source $(VIVADO_SETTINGS) >/dev/null &&,)
# -n, -q or -t when given, for the sub-makes that do not inherit MAKEFLAGS: without it make -n builds for real
SHORT_FLAGS := $(filter-out ---%,$(firstword -$(MAKEFLAGS)))
DRY_RUN := $(findstring n,$(SHORT_FLAGS))$(findstring q,$(SHORT_FLAGS))$(findstring t,$(SHORT_FLAGS))
MKIMAGE ?= mkimage
JOBS ?= $(shell nproc)

# userspace follows the ramdisk's C library, so the service gets the toolchain ADI's Buildroot selects
LINARO_NAME := gcc-linaro-7.3.1-2018.05-x86_64_arm-linux-gnueabihf
SVC_CROSS := $(BUILD)/toolchain-linaro/$(LINARO_NAME)/bin/arm-linux-gnueabihf-

TOOLCHAIN_NAME := arm-gnu-toolchain-13.3.rel1-x86_64-arm-none-linux-gnueabihf
CROSS_COMPILE := $(BUILD)/toolchain/$(TOOLCHAIN_NAME)/bin/arm-none-linux-gnueabihf-

HDL_PROJECT := $(REPO_ROOT)/hw/plutosky
BITSTREAM := $(BUILD)/hw/system_top.bit
XSA := $(BUILD)/hw/system_top.xsa
HW_SOURCES := $(wildcard $(HDL_PROJECT)/*.tcl $(HDL_PROJECT)/*.v $(HDL_PROJECT)/*.xdc) \
	$(wildcard hw/ip/*/*.v hw/dfx/*) $(HDL_PROJECT)/Makefile

include hw/dfx/rms.mk
DFX := $(BUILD)/dfx
DFX_STATIC := $(DFX)/static
# kept apart so an edit to the module flow does not force a new static build
DFX_STATIC_SCRIPTS := hw/dfx/static_impl.tcl hw/dfx/dfx_common.tcl hw/dfx/pblock_rm.xdc
DFX_RM_SCRIPTS := hw/dfx/rm_impl.tcl hw/dfx/dfx_common.tcl
STATIC_XSA := $(HDL_PROJECT)/plutosky.sdk/system_top.xsa
STATIC_RM_PARTIAL := $(DFX)/rm/$(STATIC_RM)/$(STATIC_RM)_partial.bit
VIVADO_BATCH := vivado -mode batch -nojournal -notrace
BOOTGEN ?= bootgen
# modules listed in the DFX manifest
# a release must take every module: a new static build leaves no older partial usable
ifneq ($(filter release,$(MAKECMDGOALS)),)
RMS ?= $(ALL_RMS)
endif
RMS ?= $(STATIC_RM)

# a submodule's HEAD file is rewritten on checkout, so it keys rebuilds to the pinned commit
submodule_head = $(shell git -C $(1) rev-parse --absolute-git-dir 2>/dev/null)/HEAD
ADI_HDL_HEAD := $(call submodule_head,$(ADI_HDL_DIR))
LINUX_HEAD := $(call submodule_head,$(LINUX_SRC))
BUILDROOT_HEAD := $(call submodule_head,$(BUILDROOT_SRC))

# the kernel is built from an export of the submodule with sw/linux/patches applied, so the submodule stays clean
KERNEL_SRC := $(BUILD)/linux-src
KERNEL_PATCHES := $(sort $(wildcard sw/linux/patches/*.patch))

KERNEL_OUT := $(BUILD)/linux
KERNEL_IMAGE ?= uImage-plutosky
KERNEL_TITLE ?= Linux 6.1 PlutoSky DFX
DTB_IMAGE ?= devicetree-plutosky.dtb
RAMDISK_IMAGE ?= uramdisk-plutosky.image.gz
# the vendor ramdisk stays on the card as the fallback boot: run stockboot at the U-Boot prompt
STOCK_RAMDISK := uramdisk.image.gz
# U-Boot's built-in bootargs plus the of_id that binds generic-uio nodes to uio_pdrv_genirq
KERNEL_BOOTARGS := console=ttyPS0,115200n8 root=/dev/ram rw earlyprintk uio_pdrv_genirq.of_id=generic-uio
# U-Boot relocates the ramdisk and device tree below this: it must stay under the
# lowest reserved-memory region in plutosky.dts, or the kernel's DMA pool cannot be placed
UBOOT_LOAD_LIMIT := 0x17E00000
SD_DIR := $(BUILD)/sd

SVC_SRC := sw/service
SVC_OUT := $(BUILD)/svc
CIVETWEB := third_party/civetweb
CJSON := third_party/cjson
SVC_LIB_HEADS := $(call submodule_head,$(CIVETWEB)) $(call submodule_head,$(CJSON))
SVC_BOARD_SOURCES := $(wildcard $(SVC_SRC)/hw_board*.c)
SVC_COMMON_SOURCES := $(filter-out $(SVC_BOARD_SOURCES) $(SVC_SRC)/hw_fake.c,$(wildcard $(SVC_SRC)/*.c))
SVC_HEADERS := $(wildcard $(SVC_SRC)/*.h)
SVC_HOST := $(SVC_OUT)/host/plutosky-service
SVC_TARGET := $(SVC_OUT)/target/plutosky-service
SVC_GAP_TARGET := $(SVC_OUT)/target/plutosky-service-gap-test
CAPTURE_PROBE := $(BUILD)/capture/capture-probe
SVC_TARGET_CFLAGS := -std=gnu11 -O2 -g -pthread
SVC_PORT ?= 8080
SVC_BOARD_URL := $(SVC_OUT)/board-url
SVC_INCLUDES := -I$(CIVETWEB)/include -I$(CJSON)
SVC_DEFINES := -DNO_SSL -DNO_CGI -DUSE_WEBSOCKET
HOST_CC ?= cc
# sanitizers stay on for the host build: it exists to catch memory errors before the board does
SVC_HOST_CFLAGS := -std=gnu11 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -pthread
SVC_WARNINGS := -Wall -Wextra -Werror
SVC_FIXTURES := $(SVC_SRC)/test/fixtures
UI_SRC := sw/ui
UI_OUT := $(BUILD)/ui
UI_BUNDLE := $(UI_OUT)/index.html
UI_SOURCES := $(wildcard $(UI_SRC)/src/*) $(UI_SRC)/index.html $(UI_SRC)/vite.config.ts $(UI_SRC)/tsconfig.json
UI_PACKAGES := $(UI_SRC)/node_modules/.package-lock.json
# what the UI dev server proxies to: mock (the host service) or board (the service make deploy started)
UI_BACKEND ?= mock
UI_BACKEND_URL = $(if $(filter board,$(UI_BACKEND)),$(shell cat $(SVC_BOARD_URL) 2>/dev/null),http://127.0.0.1:$(SVC_PORT))
UENV := $(BUILD)/uenv/uEnv.txt

ROOTFS_SRC := sw/rootfs
ROOTFS_OUT := $(BUILD)/buildroot
ROOTFS_SOURCES := $(shell find $(ROOTFS_SRC) -type f)
BUILDROOT_DL := $(DOWNLOADS)/buildroot
BUILDROOT_MAKE := $(MAKE) -C $(BUILDROOT_SRC) O=$(ROOTFS_OUT) BR2_EXTERNAL=$(REPO_ROOT)/$(ROOTFS_SRC) BR2_DL_DIR=$(BUILDROOT_DL)

# pin every kernel build stamp to the source commit so rebuilds are reproducible
SOURCE_DATE_EPOCH := $(shell git -C $(LINUX_SRC) log -1 --format=%ct 2>/dev/null)
KERNEL_STAMP := KBUILD_BUILD_TIMESTAMP="$(shell date -u -d @$(SOURCE_DATE_EPOCH) 2>/dev/null)" \
	KBUILD_BUILD_USER=plutosky KBUILD_BUILD_HOST=build KBUILD_BUILD_VERSION=1
# vmlinux debug info feeds the build-ID note copied into zImage, so the checkout
# path must be mapped out of it too or the image differs per checkout
# build/ may be a link: the compiler sees its real path, which the first map does not match
KERNEL_PREFIX_MAP := -ffile-prefix-map=$(REPO_ROOT)/= -ffile-prefix-map=$(shell readlink -m $(BUILD))/=build/
KERNEL_MAKE := $(MAKE) -C $(KERNEL_SRC) O=$(KERNEL_OUT) ARCH=arm CROSS_COMPILE=$(CROSS_COMPILE) \
	KCFLAGS="$(KERNEL_PREFIX_MAP)" KAFLAGS="$(KERNEL_PREFIX_MAP)"

.PHONY: all fetch toolchain bitstream boot kernel dtb uenv bundle check \
	check-dts check-defconfig sim reports rm dfx-check release ssh-setup backup flash smoke shell-test load-rm exit-test \
	svc-host svc-test svc-mock svc deploy svc-attach svc-board-test ui ui-dev ui-test ui-board-test rootfs phase2-test spectrum-test fm-test fm-audio-test long-run recorder-long-run failed-switch-test phase3-test ui-perf capture-probe capture-test radio-limits recorder-test recorder-gap-test \
	crash-test lost-client-test board-test \
	clean distclean help FORCE

all: bundle

help:
	@echo "fetch            download and verify pinned vendor files and toolchain"
	@echo "toolchain        extract the pinned cross toolchain into build/toolchain"
	@echo "bitstream        synthesize the static design, implement it with null-v1 (DFX), write the DFX manifest"
	@echo "rm RM=<name>     build one module's partial bitstream against the locked static design"
	@echo "dfx-check        implement null-v1 again against the locked static design and run pr_verify"
	@echo "release          from a clean tree: rebuild so every build ID is HEAD, then dfx-check and bundle"
	@echo "boot             package BOOT.bin (vendor FSBL + bitstream + vendor U-Boot)"
	@echo "kernel           build the Linux uImage from sw/linux/plutosky_dfx_defconfig, with sw/linux/patches applied"
	@echo "rootfs           build the root filesystem ramdisk with Buildroot, holding the device service and the UI"
	@echo "dtb              compile sw/devicetree/plutosky.dts"
	@echo "uenv             generate uEnv.txt selecting KERNEL_IMAGE, DTB_IMAGE and RAMDISK_IMAGE"
	@echo "bundle           assemble the SD card file set and manifest in build/sd"
	@echo "check            check-dts and check-defconfig"
	@echo "check-dts        vendor device tree round trip, then diff against plutosky.dts"
	@echo "check-defconfig  committed defconfig is stable under olddefconfig"
	@echo "sim              lint and simulate the custom RTL in hw/ip (verilator, iverilog, xsim)"
	@echo "reports          Vivado utilization and timing reports into build/hw/reports"
	@echo "ssh-setup        add the SSH files for the SD card to build/sd; make bundle does it too"
	@echo "backup           snapshot the board's SD FAT partition (read only)"
	@echo "flash            back up, then replace the SD card contents with build/sd"
	@echo "smoke            run the on-board checks over SSH, pass or fail per step"
	@echo "shell-test       run the static shell and egress DMA checks over SSH"
	@echo "load-rm          load RM=<name> from the DFX manifest onto the board and check it"
	@echo "exit-test        DFX exit test (DFX-13): partial loads of null-v1 through the service, then all board checks"
	@echo "svc-host         build the device service for the build host, with the fake hardware layer"
	@echo "svc-test         start the host service and run the API contract test against it"
	@echo "svc-mock         run the host service on port SVC_PORT, serving the built UI"
	@echo "ui               type-check and bundle the browser UI into build/ui"
	@echo "ui-dev           run the UI dev server, proxying to UI_BACKEND=mock (default) or board"
	@echo "ui-test          load the built UI in headless Chromium against the mock, or against URL=<base-url>"
	@echo "ui-board-test    the same browser test against the service make deploy started"
	@echo "ui-perf          measure the browser frame rate and the waterfall latency against the deployed service"
	@echo "svc              cross-build the device service for the board, with the real hardware layer"
	@echo "deploy           copy the service, the UI and the DFX files to the board over SSH and start it"
	@echo "svc-attach       record the URL of the service the board started at boot, for the board tests"
	@echo "svc-board-test   run the API contract test against the service make deploy or make svc-attach recorded"
	@echo "spectrum-test    check a loopback tone at every FFT size, from spectrum-v1 and from the static spectrum"
	@echo "fm-test          check fm-v1's readouts, squelch, retune marks and audio against loopback tones"
	@echo "fm-audio-test    check every fm-v1 audio frame arrives in time while a recording downloads"
	@echo "long-run         play fm-v1 with the spectrum view open for LONG_RUN_MINUTES (60) and check the limits"
	@echo "recorder-long-run record the loopback count at 4 MSPS for LONG_RUN_MINUTES, every sample checked"
	@echo "failed-switch-test switch to modules that cannot load, and check the rollback; FAILED_SWITCH_ARGS=--partial for the wrong-device bitstream"
	@echo "phase2-test      Phase 2 exit test: mock, board and dev server checks against the service the board booted"
	@echo "phase3-test      Phase 3 exit test (DFX-14): 100 switches between null-v1 and spectrum-v1, switch times, service CPU and memory"
	@echo "recorder-test    record the loopback count through the deployed service: every rate, switches, ring setup, CPU"
	@echo "recorder-gap-test  deploy the forced-gap build, check a real gap against the count, deploy the normal build"
	@echo "crash-test       kill the service the board started at boot, and check it comes back with nothing left over"
	@echo "lost-client-test cut requests short and kill the browser mid-play, mid-recording and mid-load, and check the service"
	@echo "board-test       every on-board check in one go, one line each; BOARD_TEST_ARGS=--deploy adds the ones that replace the service"
	@echo "clean            remove build outputs, keep downloads, toolchain and kernel tree"
	@echo "distclean        remove build/ and the Vivado project output"

fetch: $(BUILD)/.fetched

$(BUILD)/.fetched: third_party/downloads.lock tools/fetch.sh
	tools/fetch.sh $(DOWNLOADS)
	@touch $@

toolchain: $(BUILD)/toolchain/.extracted

TOOLCHAIN_TARBALL := $(DOWNLOADS)/toolchain/$(TOOLCHAIN_NAME).tar.xz

$(TOOLCHAIN_TARBALL): | $(BUILD)/.fetched

# keyed to the tarball, which fetch.sh never rewrites once verified, so a
# re-fetch does not wipe a toolchain that a running build is using
$(BUILD)/toolchain/.extracted: $(TOOLCHAIN_TARBALL)
	rm -rf $(BUILD)/toolchain && mkdir -p $(BUILD)/toolchain
	tar -xJf $< -C $(BUILD)/toolchain
	@touch $@

# ADI's project make owns dependency tracking for the IP library and project
# and synthesizes the static design; the DFX flow then implements it
# MAKEFLAGS keeps only DRY_RUN: ADI's make turns every command-line variable it inherits,
# such as RMS, into a separate project directory and builds the design there
bitstream:
	# the IP cache keys our own RTL modules by parameters only: kept, a changed source reuses a stale netlist
	@for xci in $(ADI_HDL_DIR)/ipcache/*/*/*/*.xci; do \
		if grep -qs 'library="module_ref"' "$$xci"; then rm -rf "$$(dirname "$$xci")"; fi; \
	done
	$(VIVADO_ENV) MAKEFLAGS=$(DRY_RUN) $(MAKE) -C $(HDL_PROJECT)
	@! grep -n "s_axis_adc_t[a-z]*(.*1'b0" $(HDL_PROJECT)/plutosky.gen/sources_1/bd/system/synth/system.v || \
		{ echo "bitstream: the block design tied a shell's sample input to 0"; exit 1; }
	$(MAKE) $(DFX)/manifest.json
	mkdir -p $(BUILD)/hw
	cp $(DFX_STATIC)/system_top.bit $(BITSTREAM)
	cp $(STATIC_XSA) $(XSA)

.SECONDEXPANSION:

# BUILD_ID is the commit at synthesis time, as for the static build ID
$(DFX)/rm/%/synth.dcp: $$(RM_$$*_SOURCES) hw/dfx/rm_synth.tcl hw/dfx/dfx_common.tcl
	mkdir -p $(@D)
	git describe --always --dirty --abbrev=8 --exclude '*' > $(@D)/build_id.txt
	cd $(@D) && $(VIVADO_ENV) $(VIVADO_BATCH) -log synth.log -source $(REPO_ROOT)/hw/dfx/rm_synth.tcl \
		-tclargs $(@D) $* $$(git -C $(REPO_ROOT) rev-parse --short=8 HEAD) \
		$(addprefix $(REPO_ROOT)/,$(RM_$*_SOURCES))

# one Vivado run writes all four files; the locked checkpoint is written last,
# so its recipe touches the other three to keep them newer than it
$(DFX_STATIC)/system_top.bit $(DFX_STATIC)/config_routed.dcp $(STATIC_RM_PARTIAL): $(DFX_STATIC)/static_locked.dcp ;

$(DFX_STATIC)/static_locked.dcp: $(STATIC_XSA) $(DFX)/rm/$(STATIC_RM)/synth.dcp $(DFX_STATIC_SCRIPTS)
	mkdir -p $(DFX_STATIC)
	cd $(DFX_STATIC) && $(VIVADO_ENV) $(VIVADO_BATCH) -log static_impl.log \
		-source $(REPO_ROOT)/hw/dfx/static_impl.tcl -tclargs $(HDL_PROJECT)/plutosky.xpr \
		$(DFX_STATIC) $(STATIC_RM) $(DFX)/rm/$(STATIC_RM)/synth.dcp $(DFX)/rm/$(STATIC_RM)
	touch $(DFX_STATIC)/system_top.bit $(DFX_STATIC)/config_routed.dcp $(STATIC_RM_PARTIAL)

# RM selects the module: make rm RM=<name>
rm: $(DFX)/rm/$(RM)/$(RM)_partial.bit.bin $(DFX)/rm/$(RM)/$(RM).dtbo

$(DFX)/rm/%_partial.bit: $(DFX)/rm/$$(*D)/synth.dcp $(DFX_STATIC)/static_locked.dcp $(DFX_RM_SCRIPTS)
	cd $(@D) && $(VIVADO_ENV) $(VIVADO_BATCH) -log rm_impl.log -source $(REPO_ROOT)/hw/dfx/rm_impl.tcl \
		-tclargs $(DFX_STATIC) $(*F) $(@D)/synth.dcp $(@D)

# the Linux FPGA manager on Zynq takes bootgen's byte-swapped form, not Vivado's .bin
%.bit.bin: %.bit
	cd $(@D) && printf 'all:\n{\n\t%s\n}\n' $(<F) > $(<F).bif && \
		$(VIVADO_ENV) $(BOOTGEN) -arch zynq -image $(<F).bif -process_bitstream bin -w on

# no -@: overlays reach the base tree by target-path only, never by label
$(DFX)/rm/%.dtbo: sw/devicetree/overlays/$$(*F).dtso
	mkdir -p $(@D)
	dtc -q -I dts -O dtb -o $@ $<

$(DFX)/manifest.json: $(DFX_STATIC)/system_top.bit $$(foreach rm,$$(RMS),$(DFX)/rm/$$(rm)/$$(rm)_partial.bit.bin) \
		$$(foreach rm,$$(RMS),$(DFX)/rm/$$(rm)/$$(rm).dtbo) \
		tools/write-dfx-manifest.py
	tools/write-dfx-manifest.py $@ $(HDL_PROJECT)/static_build_id.json $(DFX_STATIC)/system_top.bit \
		$(foreach rm,$(RMS),$(rm)=$(firstword $(RM_$(rm)_SOURCES)))

# implements the boot-time RM a second time, against the locked static, and
# runs pr_verify: the path every later RM takes
dfx-check: $(DFX_STATIC)/static_locked.dcp $(DFX_RM_SCRIPTS)
	mkdir -p $(DFX)/check
	cd $(DFX)/check && $(VIVADO_ENV) $(VIVADO_BATCH) -log rm_impl.log -source $(REPO_ROOT)/hw/dfx/rm_impl.tcl \
		-tclargs $(DFX_STATIC) $(STATIC_RM) $(DFX)/rm/$(STATIC_RM)/synth.dcp $(DFX)/check

# an edit under hw/ or a new ADI HDL pin re-runs ADI's make, which decides what to rebuild
$(BITSTREAM): $(HW_SOURCES) $(ADI_HDL_HEAD)
	$(MAKE) bitstream

boot: $(BUILD)/boot/BOOT.bin

$(BUILD)/boot/BOOT.bin: $(BITSTREAM) $(BUILD)/toolchain/.extracted tools/make-boot.sh
	$(VIVADO_ENV) tools/make-boot.sh $(DOWNLOADS)/vendor/BOOT.bin $(BITSTREAM) \
		$(CROSS_COMPILE) $(BUILD)/boot

kernel: $(BUILD)/kernel/$(KERNEL_IMAGE)

# depends on the folder too: its date changes when a patch is removed, which no other prerequisite shows
# exported files carry the commit's date: objects kept from an earlier export look newer and would stay in the kernel
# .scmversion carries the release suffix git would have given, since the export has no git data
$(KERNEL_SRC)/.patched: $(LINUX_HEAD) $(KERNEL_PATCHES) sw/linux/patches
	rm -rf $(KERNEL_SRC) $(KERNEL_OUT) && mkdir -p $(KERNEL_SRC)
	git -C $(LINUX_SRC) archive HEAD | tar -x -C $(KERNEL_SRC)
	for patch in $(KERNEL_PATCHES); do patch -s -d $(KERNEL_SRC) -p1 < $$patch; done
	echo "$$(git -C $(LINUX_SRC) describe | sed -E 's/^v[^-]*//')-plutosky" > $(KERNEL_SRC)/.scmversion
	@touch $@

$(BUILD)/kernel/$(KERNEL_IMAGE): sw/linux/plutosky_dfx_defconfig $(BUILD)/toolchain/.extracted \
		$(KERNEL_SRC)/.patched
	mkdir -p $(KERNEL_OUT) $(BUILD)/kernel
	cp sw/linux/plutosky_dfx_defconfig $(KERNEL_OUT)/.config
	$(KERNEL_MAKE) olddefconfig
	$(KERNEL_STAMP) $(KERNEL_MAKE) -j$(JOBS) zImage
	SOURCE_DATE_EPOCH=$(SOURCE_DATE_EPOCH) $(MKIMAGE) -A arm -O linux -T kernel -C none \
		-a 0x8000 -e 0x8000 -n "$(KERNEL_TITLE)" \
		-d $(KERNEL_OUT)/arch/arm/boot/zImage $@

dtb: $(BUILD)/dt/$(DTB_IMAGE)

# no -@: labels are gone after decompiling, so -@ would emit an empty __symbols__
# and break overlays; the tree carries the vendor __symbols__ node as literal data
$(BUILD)/dt/$(DTB_IMAGE): sw/devicetree/plutosky.dts
	mkdir -p $(BUILD)/dt
	dtc -q -I dts -O dtb -o $@ $<

uenv: $(UENV)

# regenerated every run because KERNEL_IMAGE and DTB_IMAGE can change on the command
# line; replaced only when the content differs, so its timestamp tracks real changes
$(UENV): $(BUILD)/.fetched FORCE
	mkdir -p $(@D)
	sed -e 's/^kernel_image=.*/kernel_image=$(KERNEL_IMAGE)/' \
		-e 's/^devicetree_image=.*/devicetree_image=$(DTB_IMAGE)/' \
		-e 's/^ramdisk_image=.*/ramdisk_image=$(RAMDISK_IMAGE)/' \
		-e 's/^initrd_high=.*/initrd_high=$(UBOOT_LOAD_LIMIT)/' \
		-e 's/^fdt_high=.*/fdt_high=$(UBOOT_LOAD_LIMIT)/' \
		$(DOWNLOADS)/vendor/uEnv.txt > $@.new
	echo 'bootargs=$(KERNEL_BOOTARGS)' >> $@.new
	echo 'stockboot=setenv ramdisk_image $(STOCK_RAMDISK); load mmc 0 $${fit_load_address} $${kernel_image} && load mmc 0 $${devicetree_load_address} $${devicetree_image} && load mmc 0 $${ramdisk_load_address} $${ramdisk_image} && bootm $${fit_load_address} $${ramdisk_load_address} $${devicetree_load_address}' >> $@.new
	if cmp -s $@.new $@; then rm $@.new; else mv $@.new $@; fi

# emptied first: the manifest hashes every file present, so leftovers would be listed
bundle: boot kernel dtb uenv rootfs
	rm -rf $(SD_DIR) && mkdir -p $(SD_DIR)
	cp $(BUILD)/boot/BOOT.bin $(BUILD)/kernel/$(KERNEL_IMAGE) $(BUILD)/dt/$(DTB_IMAGE) \
		$(BUILD)/rootfs/$(RAMDISK_IMAGE) $(DOWNLOADS)/vendor/$(STOCK_RAMDISK) $(UENV) $(SD_DIR)/
	tools/stage-dfx.py $(DFX)/manifest.json $(SD_DIR)
	tools/write-manifest.py $(SD_DIR) $(BITSTREAM)
	@tools/ssh-setup.py --optional $(SD_DIR)

rootfs: $(BUILD)/rootfs/$(RAMDISK_IMAGE)

# Buildroot fetches its package sources itself and checks them against its own hash files;
# the toolchain tarball is the one already pinned in downloads.lock
# exported for this target only, so the password is not echoed with the recipe
$(BUILD)/rootfs/$(RAMDISK_IMAGE): export PLUTOSKY_ROOT_PASSWORD = $(ROOTFS_ROOT_PASSWORD)

# .env is a prerequisite because the root password comes from it
$(BUILD)/rootfs/$(RAMDISK_IMAGE): $(SVC_TARGET) $(UI_BUNDLE) $(ROOTFS_SOURCES) $(BUILDROOT_HEAD) $(wildcard .env)
	mkdir -p $(BUILDROOT_DL)/toolchain-external-linaro-arm $(@D)
	ln -sf $(LINARO_TARBALL) $(BUILDROOT_DL)/toolchain-external-linaro-arm/
	$(BUILDROOT_MAKE) plutosky_defconfig
	PLUTOSKY_SERVICE=$(SVC_TARGET) PLUTOSKY_UI_DIR=$(UI_OUT) \
		PLUTOSKY_VERSION=$$(git describe --always --dirty) $(BUILDROOT_MAKE)
	$(MKIMAGE) -A arm -O linux -T ramdisk -C gzip -n "PlutoSky DFX root filesystem" \
		-d $(ROOTFS_OUT)/images/rootfs.cpio.gz $@

check: check-dts check-defconfig

# the pristine decompilation must recompile to the vendor DTB byte for byte,
# so any difference in plutosky.dts is attributable to its own edits
check-dts: $(BUILD)/.fetched
	mkdir -p $(BUILD)/dt
	dtc -q -I dts -O dtb -o $(BUILD)/dt/vendor-roundtrip.dtb sw/devicetree/vendor-decompiled.dts
	cmp $(BUILD)/dt/vendor-roundtrip.dtb $(DOWNLOADS)/vendor/devicetree.dtb
	@echo "check-dts: vendor round trip is byte identical"
	@diff sw/devicetree/vendor-decompiled.dts sw/devicetree/plutosky.dts || true

check-defconfig: $(BUILD)/toolchain/.extracted
	mkdir -p $(KERNEL_OUT)
	cp sw/linux/plutosky_dfx_defconfig $(KERNEL_OUT)/.config
	$(KERNEL_MAKE) olddefconfig savedefconfig >/dev/null
	cmp $(KERNEL_OUT)/defconfig sw/linux/plutosky_dfx_defconfig
	@echo "check-defconfig: committed defconfig is stable under olddefconfig"

# true when the DFX manifest was built from HEAD with a clean tree and lists every module in RMS
RELEASE_IDS_MATCH = head=$$(git rev-parse HEAD); manifest=$(DFX)/manifest.json; \
	[ -f $$manifest ] && grep -q "\"commit\": \"$$head\"" $$manifest \
	&& ! grep -q '"clean": false' $$manifest \
	&& ! grep '"build_id"' $$manifest | grep -qv "\"$${head:0:8}\"" \
	$(foreach rm,$(RMS),&& grep -q '"$(rm)": {' $$manifest)

# make rebuilds on file changes, not on commits, so after a commit the build
# IDs would stay at the older commit: this forces synthesis when they differ
# rm has its own line: make -n runs every line that names MAKE
release:
	@test -z "$$(git status --porcelain)" || { echo "release: uncommitted changes, commit first"; exit 1; }
	@tools/ssh-setup.py --optional --check $(SD_DIR)
	@if $(RELEASE_IDS_MATCH); then \
		echo "release: build IDs already match HEAD"; \
	else \
		$(VIVADO_ENV) MAKEFLAGS=$(DRY_RUN) $(MAKE) -C $(HDL_PROJECT) clean; \
	fi
	@$(RELEASE_IDS_MATCH) || rm -f $(foreach rm,$(RMS),$(DFX)/rm/$(rm)/synth.dcp)
	$(MAKE) bitstream RMS="$(RMS)"
	$(MAKE) dfx-check
	$(MAKE) bundle RMS="$(RMS)"
	@$(RELEASE_IDS_MATCH) || { echo "release: build IDs do not match HEAD"; exit 1; }
	@echo "release: bundle and DFX manifest built from $$(git rev-parse --short=8 HEAD)"

# ingress_cdc runs in Vivado's simulator: the XPM FIFO model needs it
sim:
	$(VIVADO_ENV) $(MAKE) -C hw/ip sim SIM_BUILD=$(BUILD)/sim

# written by the DFX implementation run itself
reports: $(DFX_STATIC)/static_locked.dcp
	@ls $(DFX_STATIC)/reports/*

ssh-setup:
	@tools/ssh-setup.py $(SD_DIR)

backup:
	tools/backup-pluto-sd.py

# deliberately not dependent on bundle: it flashes what make bundle last built
flash:
	tools/flash-pluto-sd.py $(FLASH_ARGS)

smoke:
	tools/smoke-test.py $(SMOKE_ARGS)

shell-test:
	tools/shell-test.py $(SHELL_TEST_ARGS)

# loads what make rm and the manifest last built: make load-rm RM=<name>
load-rm:
	tools/load-rm.py $(RM) --manifest $(DFX)/manifest.json

# through the service make deploy started; EXIT_TEST_DIRECT=1 loads with load-rm instead, service stopped
exit-test:
	@test -n "$(EXIT_TEST_DIRECT)" -o -f $(SVC_BOARD_URL) || { echo "exit-test: run make deploy first"; exit 1; }
	tools/dfx-exit-test.py --manifest $(DFX)/manifest.json \
		$(if $(EXIT_TEST_DIRECT),--direct,--url $$(cat $(SVC_BOARD_URL))) $(EXIT_TEST_ARGS)

# against a board that booted the service from its root filesystem: nothing is deployed
phase2-test: $(SVC_HOST) $(UI_BUNDLE)
	tools/phase2-test.py

# switches null-v1 and spectrum-v1 through the service make deploy started; PHASE3_TEST_ARGS="--switches N"
phase3-test:
	@test -f $(SVC_BOARD_URL) || { echo "phase3-test: run make deploy first"; exit 1; }
	tools/phase3-test.py --url $$(cat $(SVC_BOARD_URL)) --manifest $(DFX)/manifest.json $(PHASE3_TEST_ARGS)

# checks a loopback tone from spectrum-v1 and from the static spectrum, through the service make deploy started
spectrum-test:
	@test -f $(SVC_BOARD_URL) || { echo "spectrum-test: run make deploy first"; exit 1; }
	tools/spectrum-test.py --url $$(cat $(SVC_BOARD_URL))

# checks fm-v1 against loopback tones, through the service make deploy started
fm-test:
	@test -f $(SVC_BOARD_URL) || { echo "fm-test: run make deploy first"; exit 1; }
	tools/fm-test.py --url $$(cat $(SVC_BOARD_URL))

# fm-v1's audio frames while a 30.72 MSPS recording downloads at the link's full rate
fm-audio-test:
	@test -f $(SVC_BOARD_URL) || { echo "fm-audio-test: run make deploy first"; exit 1; }
	tools/fm-audio-test.py --url $$(cat $(SVC_BOARD_URL))

# PRF-03: fm-v1 playing in headless Chromium with the spectrum view open; the log goes to build/long-run
LONG_RUN_MINUTES ?= 60
long-run: $(UI_PACKAGES)
	@test -f $(SVC_BOARD_URL) || { echo "long-run: run make deploy first"; exit 1; }
	node $(UI_SRC)/test/long-run.mjs --url $$(cat $(SVC_BOARD_URL)) --minutes $(LONG_RUN_MINUTES) \
		--log $(BUILD)/long-run/fm-spectrum-$$(date -u +%Y%m%dT%H%M%SZ).csv

# PRF-03 for the recorder: one recording at 4 MSPS, under the link's rate, to its limit
recorder-long-run: $(CAPTURE_PROBE)
	@test -f $(SVC_BOARD_URL) || { echo "recorder-long-run: run make deploy first"; exit 1; }
	tools/recorder-test.py --url $$(cat $(SVC_BOARD_URL)) --probe $(CAPTURE_PROBE) --long --rates 4000000 \
		--seconds $$(( $(LONG_RUN_MINUTES) * 60 ))

# S7 on the board: deploys with a test manifest of broken modules, then the normal one again
failed-switch-test: $(SVC_TARGET) $(UI_BUNDLE)
	tools/failed-switch-test.py --dfx-manifest $(DFX)/manifest.json --binary $(SVC_TARGET) --ui-dir $(UI_OUT) \
		--port $(SVC_PORT) --url-file $(SVC_BOARD_URL) $(FAILED_SWITCH_ARGS)

svc-host: $(SVC_HOST)

# rewritten only when the revision or dirty state changes, so an unchanged tree does not relink
$(SVC_OUT)/build_id.h: FORCE
	@mkdir -p $(SVC_OUT)
	@printf '#define SERVICE_BUILD_ID "%s"\n#define SERVICE_BUILD_CLEAN %s\n' "$$(git rev-parse --short=7 HEAD)" \
		"$$(test -z "$$(git status --porcelain)" && echo 1 || echo 0)" > $@.new
	@cmp -s $@.new $@ && rm $@.new || mv $@.new $@

# vendored libraries are compiled without our warning flags
$(SVC_OUT)/host/third_party.o: $(SVC_LIB_HEADS)
	@mkdir -p $(dir $@)
	$(HOST_CC) $(SVC_HOST_CFLAGS) -w $(SVC_DEFINES) $(SVC_INCLUDES) -c $(CIVETWEB)/src/civetweb.c -o $(SVC_OUT)/host/civetweb.o
	$(HOST_CC) $(SVC_HOST_CFLAGS) -w -c $(CJSON)/cJSON.c -o $(SVC_OUT)/host/cJSON.o
	$(HOST_CC) -r -nostdlib $(SVC_OUT)/host/civetweb.o $(SVC_OUT)/host/cJSON.o -o $@

$(SVC_HOST): $(SVC_COMMON_SOURCES) $(SVC_SRC)/hw_fake.c $(SVC_HEADERS) $(SVC_OUT)/host/third_party.o $(SVC_OUT)/build_id.h
	$(HOST_CC) $(SVC_HOST_CFLAGS) $(SVC_WARNINGS) $(SVC_DEFINES) $(SVC_INCLUDES) -include $(SVC_OUT)/build_id.h \
		$(SVC_COMMON_SOURCES) $(SVC_SRC)/hw_fake.c $(SVC_OUT)/host/third_party.o -lm -o $@

svc-test: $(SVC_HOST)
	tools/svc-contract-test.py --spawn $(SVC_HOST) --dfx-manifest $(SVC_FIXTURES)/dfx/manifest.json \
		--ui-dir $(SVC_FIXTURES)/ui

# the host service with the fake hardware layer, serving the built UI: the offline development backend
svc-mock: $(SVC_HOST) $(UI_BUNDLE)
	$(SVC_HOST) --dfx-manifest $(SVC_FIXTURES)/dfx/manifest.json --listen 127.0.0.1:$(SVC_PORT) --ui-dir $(UI_OUT)

$(UI_PACKAGES): $(UI_SRC)/package.json $(UI_SRC)/package-lock.json
	cd $(UI_SRC) && npm ci
	@touch $@

ui: $(UI_BUNDLE)

$(UI_BUNDLE): $(UI_SOURCES) $(UI_PACKAGES)
	cd $(UI_SRC) && npm run build
	@touch $@

# URL=<base-url> tests a service or dev server that is already running; without it the mock is started
ui-test: $(SVC_HOST) $(UI_BUNDLE)
	node $(UI_SRC)/test/ui-test.mjs $(if $(URL),--url $(URL),--spawn $(SVC_HOST) \
		--dfx-manifest $(SVC_FIXTURES)/dfx/manifest.json --ui-dir $(UI_OUT))

ui-board-test: $(UI_PACKAGES)
	@test -f $(SVC_BOARD_URL) || { echo "ui-board-test: run make deploy first"; exit 1; }
	node $(UI_SRC)/test/ui-test.mjs --url $$(cat $(SVC_BOARD_URL))

# measurements only, no pass condition; UI_PERF_ARGS="--seconds N --steps N"
ui-perf: $(UI_PACKAGES)
	@test -f $(SVC_BOARD_URL) || { echo "ui-perf: run make deploy first"; exit 1; }
	node $(UI_SRC)/test/ui-perf.mjs --url $$(cat $(SVC_BOARD_URL)) $(UI_PERF_ARGS)

ui-dev: $(UI_PACKAGES)
	@test -n "$(UI_BACKEND_URL)" || { echo "ui-dev: run make deploy first"; exit 1; }
	cd $(UI_SRC) && PLUTOSKY_BACKEND=$(UI_BACKEND_URL) npm run dev

svc: $(SVC_TARGET)

LINARO_TARBALL := $(DOWNLOADS)/toolchain/$(LINARO_NAME).tar.xz

$(LINARO_TARBALL): | $(BUILD)/.fetched

$(BUILD)/toolchain-linaro/.extracted: $(LINARO_TARBALL)
	mkdir -p $(BUILD)/toolchain-linaro
	tar -xJf $< -C $(BUILD)/toolchain-linaro
	@touch $@

$(SVC_OUT)/target/third_party.o: $(SVC_LIB_HEADS) $(BUILD)/toolchain-linaro/.extracted
	@mkdir -p $(dir $@)
	$(SVC_CROSS)gcc $(SVC_TARGET_CFLAGS) -w $(SVC_DEFINES) $(SVC_INCLUDES) -c $(CIVETWEB)/src/civetweb.c -o $(SVC_OUT)/target/civetweb.o
	$(SVC_CROSS)gcc $(SVC_TARGET_CFLAGS) -w -c $(CJSON)/cJSON.c -o $(SVC_OUT)/target/cJSON.o
	$(SVC_CROSS)gcc -r -nostdlib $(SVC_OUT)/target/civetweb.o $(SVC_OUT)/target/cJSON.o -o $@

$(SVC_TARGET): $(SVC_COMMON_SOURCES) $(SVC_BOARD_SOURCES) $(SVC_HEADERS) $(SVC_OUT)/target/third_party.o $(SVC_OUT)/build_id.h
	$(SVC_CROSS)gcc $(SVC_TARGET_CFLAGS) $(SVC_WARNINGS) $(SVC_DEFINES) $(SVC_INCLUDES) -include $(SVC_OUT)/build_id.h \
		$(SVC_COMMON_SOURCES) $(SVC_BOARD_SOURCES) $(SVC_OUT)/target/third_party.o -lm -o $@

# a test build: a recording runs past its reserve until the ring runs out; make recorder-gap-test only
$(SVC_GAP_TARGET): $(SVC_COMMON_SOURCES) $(SVC_BOARD_SOURCES) $(SVC_HEADERS) $(SVC_OUT)/target/third_party.o $(SVC_OUT)/build_id.h
	$(SVC_CROSS)gcc $(SVC_TARGET_CFLAGS) $(SVC_WARNINGS) $(SVC_DEFINES) -DCAPTURE_FORCE_GAP $(SVC_INCLUDES) \
		-include $(SVC_OUT)/build_id.h $(SVC_COMMON_SOURCES) $(SVC_BOARD_SOURCES) $(SVC_OUT)/target/third_party.o -lm -o $@

# the capture probe runs on the board and links the root filesystem's libiio
$(CAPTURE_PROBE): tools/capture-probe.c
	mkdir -p $(@D)
	$(SVC_CROSS)gcc --sysroot=$(ROOTFS_OUT)/staging $(SVC_TARGET_CFLAGS) $(SVC_WARNINGS) $< -liio -o $@

capture-probe: $(CAPTURE_PROBE)

# measures the raw IQ capture path stage by stage, through the service svc-attach or deploy found
capture-test: $(CAPTURE_PROBE)
	@test -f $(SVC_BOARD_URL) || { echo "capture-test: run make svc-attach or make deploy first"; exit 1; }
	tools/capture-test.py --url $$(cat $(SVC_BOARD_URL)) --probe $(CAPTURE_PROBE) $(CAPTURE_TEST_ARGS)

# measures the radio beyond the AD9363 datasheet: interface timing, tuning range, heat, passband
radio-limits: $(CAPTURE_PROBE)
	@test -f $(SVC_BOARD_URL) || { echo "radio-limits: run make svc-attach or make deploy first"; exit 1; }
	tools/radio-limits.py --url $$(cat $(SVC_BOARD_URL)) --probe $(CAPTURE_PROBE) $(RADIO_LIMITS_ARGS)

# the recorder in the service make deploy installed, recording the loopback count: every rate, decoder
# switches, ring setup, CPU and memory
recorder-test: $(CAPTURE_PROBE)
	@test -f $(SVC_BOARD_URL) || { echo "recorder-test: run make deploy first"; exit 1; }
	tools/recorder-test.py --url $$(cat $(SVC_BOARD_URL)) --probe $(CAPTURE_PROBE) $(RECORDER_TEST_ARGS)

# deploys the forced-gap build, checks a real gap against the loopback count, then deploys the normal build
# whatever the check found: the recipe shell stops at the first failure otherwise
recorder-gap-test: $(CAPTURE_PROBE) $(SVC_GAP_TARGET) $(SVC_TARGET) $(UI_BUNDLE)
	tools/deploy-service.py --binary $(SVC_GAP_TARGET) --dfx-manifest $(DFX)/manifest.json --ui-dir $(UI_OUT) \
		--port $(SVC_PORT) --url-file $(SVC_BOARD_URL)
	status=0; tools/recorder-test.py --url $$(cat $(SVC_BOARD_URL)) --probe $(CAPTURE_PROBE) --gap || status=$$?; \
	tools/deploy-service.py --binary $(SVC_TARGET) --dfx-manifest $(DFX)/manifest.json --ui-dir $(UI_OUT) \
		--port $(SVC_PORT) --url-file $(SVC_BOARD_URL) && exit $$status

# deploys what make bitstream and make rm last built, like make load-rm
deploy: $(SVC_TARGET) $(UI_BUNDLE)
	tools/deploy-service.py --binary $(SVC_TARGET) --dfx-manifest $(DFX)/manifest.json --ui-dir $(UI_OUT) \
		--port $(SVC_PORT) --url-file $(SVC_BOARD_URL) $(DEPLOY_ARGS)

# for a board running the service from its root filesystem, with nothing deployed
svc-attach:
	@mkdir -p $(SVC_OUT)
	tools/deploy-service.py --attach --url-file $(SVC_BOARD_URL)

svc-board-test:
	@test -f $(SVC_BOARD_URL) || { echo "svc-board-test: run make deploy or make svc-attach first"; exit 1; }
	tools/svc-contract-test.py --url $$(cat $(SVC_BOARD_URL)) --expect-ui

# needs the service the board started at boot: a deployed one is not started again
crash-test:
	@test -f $(SVC_BOARD_URL) || { echo "crash-test: run make svc-attach first"; exit 1; }
	tools/crash-test.py --url $$(cat $(SVC_BOARD_URL))

lost-client-test: $(UI_PACKAGES)
	@test -f $(SVC_BOARD_URL) || { echo "lost-client-test: run make svc-attach first"; exit 1; }
	tools/half-request-test.py --url $$(cat $(SVC_BOARD_URL))
	node $(UI_SRC)/test/killed-browser.mjs --url $$(cat $(SVC_BOARD_URL))

board-test: $(CAPTURE_PROBE) $(UI_PACKAGES)
	tools/board-test.py $(BOARD_TEST_ARGS)

clean:
	rm -rf $(UI_OUT) $(SVC_OUT)/host $(SVC_OUT)/target $(SVC_BOARD_URL) $(SVC_OUT)/build_id.h $(BUILD)/hw $(DFX) $(BUILD)/boot $(BUILD)/kernel $(BUILD)/dt $(BUILD)/uenv $(BUILD)/rootfs $(SD_DIR)

distclean: clean
	rm -rf $(BUILD)
	-$(VIVADO_ENV) $(MAKE) -C $(HDL_PROJECT) clean

FORCE:
