# Defect: `sd` re-detect could hang the console (found 2026-12-20, fixed)

**Found:** while checking `ml/system_test.py faults` in simulation (a tool check on a development build, before any M7 test), part (b) sends `sd` twice: once with the card "removed", once after it is "put back". The second `sd` was echoed but never answered. Every later command (`log 1`, `reboot`, `version`, `infer trace off`) was ignored, while the inference trace kept printing a line every second. So the scheduler and the product kept running, and only the console task was stuck. The first `sd` of that run, and the one at boot, had worked.

**Where:** with the board in that state, OpenOCD halted the core 8 times in a row (`halt`, `reg pc`, `reg lr`, `resume`, one OpenOCD session each). Raw samples (pc, lr), from the development build that hung:

```
0x08000d7c 0x08002d7d
0x08002d64 0x08002d7d
0x08002d84 0x08002d7d
0x08002d64 0x08002d7d
0x08002d64 0x08002d7d
0x08002d64 0x08002d7d
0x08002d86 0x08002d7d
0x08002d86 0x08002d7d
```

`arm-none-eabi-addr2line -f` on that build's ELF put 7 of the 8 PCs in `SD_FindSCR` and 1 in `HAL_GetTick`, called from `SD_FindSCR`; the LR was in `SD_FindSCR` every time. That ELF was replaced by the fixed build, so the addresses do not match the current code.

**Cause:** `HAL_SD_ConfigWideBusOperation()` (STM32CubeF4 1.28.3, HAL v1.8.5) reads the card's SCR in `SD_FindSCR()`. That loop leaves only on a data error flag, when RXACT clears, or on a software timeout of `SDMMC_SWDATATIMEOUT` = `0xFFFFFFFF` ms. The hardware data timeout it programs is also `0xFFFFFFFF` card clocks. When the card did not send its SCR, the console task (priority 1) spun there for good. Time slicing still gave the other priority-1 tasks (logger, monitor, heartbeat) their turns, so the product went on working. A re-detect also started from whatever state the previous DMA transfer had left in SDIO.

**Fix (`src/drivers/sdcard.c`):**
1. Every `sd_init()` first resets the SDIO peripheral (RCC force/release reset) and re-initialises both DMA streams and the HAL handle, so a re-detect always starts from the reset state.
2. The 4-bit switch is done with CMD55 + ACMD6 directly, then the block length is set. These are the same steps as `HAL_SD_ConfigWideBusOperation()` without the SCR read: the 4-bit bus is mandatory for SD memory cards (SD Physical Layer specification), and every command used has a bounded response timeout.

T6 part (b) now completes: both re-detects answer, and the run continues to the restart test.

**Check after the fix:** `sd-redetect-after-fix.log` is the raw console of the clean build `m4-capture-tools-6-g7da8293` (card inserted). It holds `version`, then `sd` 20 times in a row, 1.2 s apart, then `version` again. All 20 re-detects read block 0 over the 4-bit bus with DMA (`block 0 has 0x55AA`), and the console still answered afterwards. The no-card path is exercised by T6 part (b) itself.
