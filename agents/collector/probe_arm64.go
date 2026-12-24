//go:build arm64

package main

// arm64 无法像 x86 一样在自写内存里直接执行机器码：写入的数据与 I-cache 不保证一致，
// 需要在 EL0 执行 dc cvau / ic ivau 维护指令缓存，而 Go 汇编不易安全实现。
// 因此 arm64 探针改为把目标指令直接编译进二进制（WORD 指令字），语义等价且不依赖缓存刷新。

func execAsimdProbe()
func execAesProbe()

var compiledProbes = map[string]func(){
	"asimd": execAsimdProbe,
	"aes":   execAesProbe,
}
