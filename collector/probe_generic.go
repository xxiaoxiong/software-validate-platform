//go:build !arm64

package main

// 非 arm64 架构使用 mmap 可执行内存方式执行探针，无需内建指令。
var compiledProbes = map[string]func(){}
