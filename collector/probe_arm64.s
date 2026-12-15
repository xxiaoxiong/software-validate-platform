//go:build arm64

#include "textflag.h"

// func execAsimdProbe()
// 执行 add v0.4s, v0.4s, v0.4s（ASIMD 整数加法）。
TEXT ·execAsimdProbe(SB),NOSPLIT,$0-0
	WORD $0x4e208400
	RET

// func execAesProbe()
// 执行 aese v0.16b, v0.16b（ARMv8 Crypto Extensions）。
TEXT ·execAesProbe(SB),NOSPLIT,$0-0
	WORD $0x4e284800
	RET
