# lib/

Project libraries, compiled by PlatformIO:

- `FreeRTOS/`: FreeRTOS-Kernel (pinned version), `portable/GCC/ARM_CM4F`, `MemMang/heap_4.c` (M2)
- One folder per driver: `icm20608/`, `aht/`, `ap3216c/`, `lcd/`, `w25qxx/`, ... (M3)
- `emlearn/`: emlearn 0.23.2 C runtime for tree models (MIT, unmodified headers), used by `src/model/` (M5)
