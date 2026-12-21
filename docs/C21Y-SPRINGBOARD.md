# C21Y • identitas iOS dan layar fisik

Source lokal untuk RMX3261, iOS 16.5 20F66 dan XNU 8796. Belum dikompilasi atau diuji. Tidak ada perubahan pada boot.img.

## Identitas dan perangkat

Profil os-profiles/ios-16.5-20F66/profile.toml tetap memakai iPhone10,3 / D22AP, chip ID 0x8015, subtype 2436, skala 3, P3 dan OLED. Properti tersebut berasal dari donor. Ukuran framebuffer tidak diturunkan dari identitas donor. Provider harus memasok dimensi aktual frame komposit. Tidak ada konversi gamut atau emulasi GPU Apple.

DTS physical board tetap UMS512. Panel Skyworth 720 × 1600 memakai DSI RGB888 empat lane, 590000 kbps, escape clock 20000 kHz, pixel clock 76800000 Hz. Jalur SPI2 CS0 mode 3 maksimum 10 MHz ditujukan untuk Himax HX83102D. Node yang belum memiliki provider tetap disabled.

## Sesi board dan integrasi SpringBoard

BoardSession.hpp adalah antarmuka kernel untuk pemilik board. Semua operasi dilakukan berurutan di gate IOWorkLoop yang sama. Pemilik menyimpan sesi dan semua resource hingga stop selesai. Komponen C21YUI dibangun dari satu unit C21YUI.cpp. Menautkan arsip saja tidak memanggil start.

1. Panggil BoardSession::start dengan Resources. Pemilik menyediakan mapping kernel DPU, dua buffer DMA linear 32-bit terpisah dan dipin, format, pitch dan ukuran sumber. claim harus menjamin akses eksklusif, clock, pinmux, daya dan IRQ sentuh yang masih tertutup. Jika claim gagal, pemilik memulihkan resource yang sempat diambil.
2. Tanpa coldPanel, gunakan layer 0 aktif yang sudah sesuai. Dengan coldPanel, prepareSkyworthWithScanout menjalankan urutan bias, reset dan perintah panel. Platform::startVideo menyalakan host DSI saja. startColdScanout mengisi buffer pertama dengan hitam, memanggil flush, lalu mengatur layer 0 dan timing sebelum backlight menyala. Jangan menjalankan mode palet bersamaan. stopVideoAndLink harus menghentikan DMA sebelum melepas pemetaan.
3. Untuk sentuh, berikan mapping SPI2 dan provider IRQ beserta indeks IOKit. Pilih confirmRunningHimax untuk firmware aktif atau HimaxRAM untuk citra zero-flash Skyworth 128 KiB yang sudah diotorisasi. HimaxRAM.hpp mencocokkan tabel 13 entri, menulis kode dan konfigurasi RAM, membaca balik blok, serta menangani satu permintaan overlay. Dua overlay berbagi alamat. Penyedia wajib mengotorisasi citra, menahan reset bila gagal dan memilih transport firmware. Citra firmware tidak disertakan. Tidak ada penulisan flash permanen.
4. Sesi memanggil C21YUIService::publish dan memasang C21YTouchDevice bila header IOHIDDevice tersedia. Tanpa header tersebut, permintaan sesi sentuh gagal sebelum claim. IOInterruptEventSource diaktifkan setelah presentasi pertama yang terkonfirmasi. Work loop membaca 56 byte dari register 0x30 dengan clock maksimum 9,6 MHz. Laporan masukan ID 1 memuat 10 slot. Fitur ID 2 memberi jumlah kontak maksimum. Fault SPI atau DPU menonaktifkan IRQ dan memerlukan pemulihan oleh pemilik.
5. Compositor::subscribe memasang callback frame. lock menunggu produsen, menyinkronkan cache dan menahan IOSurface beserta descriptor sampai unlock. Laporkan satu bidang untuk gambar linear tunggal, termasuk surface nonplanar. Hanya frame opak BGRA atau RGBA 8888 tanpa proteksi diterima. presentSurface memetakan sumber baca-saja dan menyalin dengan CPU sambil mempertahankan rasio. arm dan wait memakai tiket interupsi update-done dengan batas 50 ms. IRQ DPU harus dapat berjalan selama gate sesi tertahan.
6. Panggil stop sebelum menghancurkan sesi. unsubscribe wajib menghentikan callback baru. Sesi melepas IRQ, membatalkan kontak, mengakhiri layanan dan mengembalikan resource. release menghentikan DMA atau memulihkan pemilik sebelumnya sebelum melepas buffer.

## Backend UMS512

Semua opsi baru harus diinisialisasi nol kecuali dinyatakan aktif oleh pemilik board. Mapping bersifat pinjaman selama sesi. Gunakan memori MMIO tanpa cache. Jangan mengaktifkan mode langsung dari masukan user space.

- Dengan coldPanel dan wiring, sesi memakai GPIO 132/133 untuk bias, 50 untuk reset, lock GPIO bersama dan biasWrite ke SM5109. Mapping DSI opsional di 0x20400000 mengaktifkan pengiriman paket generik VC0 dengan pemeriksaan versi dan FIFO. Jika nativeDSI tidak dipakai, prepareLink menyediakan mode perintah dan clock LP. Tanpa ClockMaps, provider juga menyiapkan PHY. Tanpa mapping DSI, sesi memakai genericWrite platform.
- pollUpdateDone memakai bit 4 DPU_INT_RAW dan menghapus hanya bit itu melalui DPU_INT_CLR. Mode ini membutuhkan kepemilikan eksklusif, sumber UPDATE_DONE pada INT_EN nonaktif dan arm/wait kosong. Bila ISR sudah mengelola status itu, tetap gunakan arm/wait pemilik. Kedua jalur memeriksa alamat aktif setelah latch.
- useHimaxSPIBoot memakai SPI2 dan AHB HX83102D untuk memeriksa ID, menghentikan sensing, memasuki safe mode, mereset TCON/ADC, menulis dan membaca balik RAM dalam blok hingga 128 byte. Dalam mode ini enterSafeMode, writeSRAM dan readSRAM berasal dari HimaxTransport. Pada jalur ini hanya otorisasi citra dan holdReset yang tetap milik provider. Timeout memerlukan pemulihan kontroler oleh pemilik sebelum sesi berikutnya.
- directFrames menerima submitFrame dari pemilik kernel di gate sesi. Kosongkan semua fungsi Compositor untuk mode ini. Pemilik wajib memasok IOSurface dan descriptor yang sesuai, menunggu produsen selesai, menyinkronkan cache dan mempertahankan akses baca sampai fungsi kembali. Kode tidak membuka objek privat IOSurface. Alternatif subscribe/lock tetap tersedia. Kedua jalur memerlukan produsen eksternal.

Rujukan Realme mencakup [DSI](https://github.com/realme-kernel-opensource/realme_C21Y-AndroidR-kernel-source/blob/master/drivers/gpu/drm/sprd/dsi/core/dsi_ctrl_r1p0.h), [DPU](https://github.com/realme-kernel-opensource/realme_C21Y-AndroidR-kernel-source/blob/master/drivers/gpu/drm/sprd/sprd_dpu.h), [HX83102D](https://github.com/realme-kernel-opensource/realme_C21Y-AndroidR-kernel-source/blob/master/drivers/input/touchscreen/himax-ts/himax_ic_HX83102.c) dan [AHB](https://github.com/realme-kernel-opensource/realme_C21Y-AndroidR-kernel-source/blob/master/drivers/input/touchscreen/himax-ts/himax_ic_incell_core.c).

## Aktivasi clock dan PHY

ClockPHY.inc hanya untuk cold start eksklusif. Resources::clocks memerlukan wiring dan mapping DSI. Pemilik mengunci domain daya, field syscon terkait dan sumber TWPLL sepanjang sesi. Pemetaan AP AHB di 0x20100000 harus mencakup register set dan clear hingga 0x2000. AP CLK di 0x20200000 dan PMU di 0x327e0000. Clock yang sudah aktif atau DPU yang sedang berjalan membuat jalur ini menolak reset. Gunakan handoff untuk panel yang sudah berjalan.

Kode memilih core 384 MHz dan DPI 153,6 MHz dibagi dua, mengatur gate dan reset, lalu membuka daya D-PHY. Untuk host eksternal, prepareLink menyiapkan DSI tanpa memprogram ulang PHY. Kode kemudian mengatur PLL referensi 26 MHz, VCO 2360 MHz, empat lane 590 Mbps, drive 5 dan timing standar. Pengiriman perintah memerlukan PLL terkunci dan status stop pada kelima lane. Untuk host eksternal, startVideo mengatur mode video host. stopVideoAndLink wajib menghentikan DMA dan membiarkan mapping tersedia untuk pengembalian clock.

Rujukan implementasi meliputi [DTS SharkL5Pro](https://github.com/realme-kernel-opensource/realme_C21Y-AndroidR-kernel-source/blob/master/arch/arm64/boot/dts/sprd/sharkl5Pro.dtsi), [clock](https://github.com/realme-kernel-opensource/realme_C21Y-AndroidR-kernel-source/blob/master/drivers/clk/sprd/sharkl5pro-clk.c) dan [D-PHY](https://github.com/realme-kernel-opensource/realme_C21Y-AndroidR-kernel-source/blob/master/drivers/gpu/drm/sprd/dphy/sprd_dphy_api.c).

## Firmware normal HX83102D

Untuk useHimaxSPIBoot, controller menghitung CRC konfigurasi yang dibandingkan dengan CRC32C dari citra dan celah nol. Kode memeriksa CRC program utama sebelum menimpa bagian akhirnya dengan overlay border nomor 2. Mode gesture dan sorting tidak digunakan saat boot normal. Setelah CRC overlay, kode membaca balik balasan 0x66, menonaktifkan reload flash dan menghapus status lama. Reset internal hanya ditujukan kepada IC sentuh. Kode menunggu balasan 0x01ec dan tanda reload 0x72c0 serta keadaan aktif sebelum mendaftarkan input. Timeout menghentikan sesi. Jalur ini belum diuji di perangkat.

## Integrasi 20F66

Pilih satu jalur berupa directFrames, subscribe atau subscribe20F66. Untuk subscribe20F66, Compositor20F66.inc mencari tepat satu IOSurfaceRoot dan satu IOMobileFramebuffer yang diterbitkan IOKit, menahan kedua referensi, lalu meneruskannya ke adapter. Tidak ada penantian di gate. Bila layanan belum ada, pemilik perlu memulai sesi setelah publikasi layanan. Adapter harus menghentikan pengiriman saat layanan berakhir dan melakukan drain saat unsubscribe. Referensi dilepas setelah unsubscribe.

## Pemilik platform dan penerimaan frame

C21YPlatform.hpp menyediakan titik masuk untuk driver board. Gunakan satu objek yang tetap hidup selama sesi. Panggil start dengan Resources yang diinisialisasi nol, PlatformDevices dan pilihan useReceiver. Siapkan dua buffer DMA yang dipin oleh pemilik IOMMU. Kosongkan video.dpu dan video.spi karena pemetaan dibuat oleh C21YPlatform. Setiap DeviceRange berisi IOService dan indeks memori perangkat. Kode memeriksa alamat fisik serta ukuran sebelum memakai mapping. Pemilik wajib mempertahankan resource dan konteks selama sesi. Jangan memanggil start dua kali.

- nativeDSI hanya berlaku pada coldPanel dengan wiring dan clocks. Host bawaan melakukan reset, mengatur clock escape, timeout, timing video burst RGB888 dan mode perintah LP. Sesudah panel siap, host meminta clock HS dan memeriksa PLL sebelum DPU berjalan. Jangan gabungkan dengan pengendali DSI lain. stopVideoAndLink pemilik tetap bertugas memastikan DMA DPU berhenti sebelum penghentian host dan pengembalian clock. Acuan register dan timing ada di [header DSI Realme](https://github.com/realme-kernel-opensource/realme_C21Y-AndroidR-kernel-source/blob/master/drivers/gpu/drm/sprd/dsi/core/dsi_ctrl_r1p0.h) dan [API DSI](https://github.com/realme-kernel-opensource/realme_C21Y-AndroidR-kernel-source/blob/master/drivers/gpu/drm/sprd/dsi/sprd_dsi_api.c).
- Untuk useReceiver, biarkan directFrames dan fungsi Compositor kosong. Adapter menyimpan referensi layanan melalui BoardSession. Pemilik framebuffer harus memanggil receive setelah fence selesai dengan IOService yang dipilih, IOSurface asli, SurfaceLease dan nomor frame meningkat. Adapter menyimpan referensi sementara, menjalankan callback dalam gate dan mengembalikan status. Pencarian layanan tidak otomatis memasang callback ke driver Apple. Hubungan antara IOSurface, descriptor dan hak akses harus dijamin pemilik.
- Untuk jalur CPU, kosongkan scanoutPage. Untuk jalur tanpa salin, panggil reservePage sebelum render. Hanya pemilik kernel boleh menerima mapping tersebut. Gunakan IOSurface yang diikat ke halaman belakang oleh pemilik DMA. Sesudah GPU selesai dan cache disinkronkan, isi scanoutPage dengan mapping yang sama, width dan height dengan 720 dan 1600 serta sourceWidth dan sourceHeight dengan ukuran sumber sebelum penskalaan. Descriptor harus mencakup tepat satu halaman, tanpa offset. Format dan pitch harus sesuai handoff. Jangan menulis ulang halaman depan sebelum dilepas oleh pergantian berikutnya.
- Jika presentasi gagal, tunggu sampai operasi penulis selesai lalu panggil cancelPage dengan pengirim dan nomor yang sama. Bila latch tidak pasti, hentikan sesi dan pulihkan kepemilikan DMA. Hentikan penerimaan dan tunggu semua callback selesai sebelum stop. Jangan melepaskan resource bila stop mengembalikan false.

## Metal di sisi produsen

userland/C21YMetal berisi source Objective-C dengan ARC serta shader Skyworth.metal untuk library Metal aplikasi produsen. Modul ini terpisah dari arsip kernel. C21YMetalPresenter memerlukan MTLDevice Mali-G52 dan MTLLibrary dari perangkat yang sama. Nama perangkat hanya filter, bukan bukti dukungan driver. Produsen memberikan dua IOSurface linear, nonplanar, opak, tanpa proteksi dan tidak saling alias. Perintah GPU melakukan aspect fit, mengisi tepi dan mengonversi kanal. Callback sukses berarti pekerjaan GPU selesai, bukan konfirmasi scanout. Pengiriman ke kernel tetap tanggung jawab produsen. Jangan memanggil present berikutnya sampai callback kembali.

inspectPoweredGPU membaca register melalui mapping provider saat daya sudah ditahan. Kode membuat tabel translasi untuk target render. Registrasi MTLDevice, compiler shader Mali, pemasangan tabel ke MMU dan penjadwalan job belum tersedia. [Panfrost](https://docs.mesa3d.org/drivers/panfrost.html) mendokumentasikan OpenGL dan Vulkan. [Metal](https://developer.apple.com/documentation/metal/mtldevice) memerlukan perangkat yang disediakan oleh driver sistem.

## Bootstrap XNU 8796

DTS perangkat mengekspor DPU sebagai arm-io/c21y-display dengan tag pertama unixnu,c21y-rmx3261-display. Patch c21y-display-personality.patch mengikuti patch storage dalam series board. KernelConfigTables memuat personality NativeC21YDisplay untuk IOPlatformDevice. Probe menolak compatible yang tidak tepat. start memastikan hanya ada satu region 0x20300000 sepanjang 0x1000, membuat work loop dan menerbitkan layanan. Registrasi itu sendiri tidak membaca register DPU atau mengambil alih framebuffer konsol.

| C21YDisplayState | Arti |
| --- | --- |
| awaiting-handoff | Layanan terdaftar. Belum menerima dua halaman DMA dan kepemilikan layar. |
| handoff-rejected | Salah satu syarat sesi tidak terpenuhi. |
| awaiting-frame | Sesi aktif dan belum menerima presentasi berhasil. |
| presenting | Sedikitnya satu pergantian buffer dikonfirmasi. Nomor pertama tersimpan di C21YFirstFrame. |
| offline | Layanan dihentikan. |

Pemilik framebuffer kernel harus memperoleh NativeC21YDisplay yang dipublikasikan, memanggil connect dan menjaga usia seluruh resource. Kosongkan devices.dpu karena berasal dari ADT. connect memeriksa identitas pengirim terhadap layanan IOMobileFramebuffer aktif sebelum claim. presentCompleted menerima satu IOSurface linear yang sudah siap dibaca dengan descriptor sah dan fence selesai. disconnect dipanggil setelah menghentikan pengiriman dan sebelum mencabut lease. Metode ini hanya tersedia di kernel. Tidak ada user client untuk menyuntikkan alamat atau frame.

## Target render Mali-G52

renderBackPage membutuhkan pemilik GPU yang sudah memberi daya dan mempunyai akses eksklusif. Jalur ini hanya untuk ARM_MALI_LPAE legacy 4 KiB dengan alamat fisik identik pada GPU dan DPU. Perangkat yang membutuhkan translasi IOMMU tambahan tidak boleh memakai jalur ini. G52ScanoutVM membuat tabel empat tingkat, satu target kontigu di VA 0x04000000, izin RW tanpa eksekusi. Tidak ada pemetaan halaman depan. Rentang GPU harus berasal dari provider tepercaya dan tidak pernah dari user space. Tabel belum dipasang di hardware. Backend render harus menjamin pekerjaan dan pemakaian tabel sudah selesai pada setiap pengembalian, termasuk kegagalan. Callback tidak boleh menunggu event yang memakai gate sesi yang sama.

Format referensi mengikuti [Panfrost MMU](https://github.com/torvalds/linux/blob/master/drivers/gpu/drm/panfrost/panfrost_mmu.c) dan [ARM io-pgtable](https://github.com/torvalds/linux/blob/master/drivers/iommu/io-pgtable-arm.c). Port [Mali-G52 merlinx](https://github.com/Dracen-W/UniXNU-merlinx/blob/e43a553ffbc20c75cd30b80fd6490bde6bdac80d/docs/drivers/community-mali-g52.md) memakai platform MT6768. Tidak ada kode PMIC MediaTek yang dimasukkan.

## Batas integrasi

Bootstrap membuat layanan board dan menunggu handoff. Source ini belum memiliki pengirim swap dari IOMobileFramebuffer 20F66 yang memanggil connect dan presentCompleted. Dua alamat reserved-memory tidak cukup untuk membuktikan pinning, sinkronisasi cache dan kepemilikan DMA. Provider pinmux, regulator dan firmware masih dibutuhkan untuk cold start dan touch. IOHIDDevice perlu header dan ABI yang cocok. NativeMetal upstream menargetkan Adreno. Belum tersedia backend pekerjaan Mali, driver Metal native, ataupun bukti SpringBoard tampil. Kode belum dibangun atau diuji.

Rujukan antarmuka mencakup [IOHIDDevice](https://github.com/apple-oss-distributions/IOHIDFamily/blob/main/IOHIDFamily/IOHIDDevice.h), [IRQ IOKit](https://github.com/apple-oss-distributions/xnu/blob/xnu-8796.121.2/iokit/IOKit/IOInterruptEventSource.h) dan [IOMemoryDescriptor](https://github.com/apple-oss-distributions/xnu/blob/xnu-8796.121.2/iokit/IOKit/IOMemoryDescriptor.h). Header publik bukan bukti kecocokan ABI 20F66.

[HakiOS](https://github.com/oosexgang/hakios-xnu-kernel) mendokumentasikan render software pada perangkat lain. [Panduan porting](https://github.com/oosexgang/hakios-xnu-kernel/blob/HEAD/Documentation/porting.md) dan [driver](https://github.com/oosexgang/hakios-xnu-kernel/blob/HEAD/Documentation/drivers.md) digunakan sebagai rujukan arsitektur. Tidak ada boot-arg gpu=0 yang diasumsikan didukung oleh XNU C21Y. Referensi register Mali berasal dari [Panfrost](https://github.com/torvalds/linux/tree/master/drivers/gpu/drm/panfrost). Tidak ada kode HakiOS, firmware atau file iOS yang diimpor.
