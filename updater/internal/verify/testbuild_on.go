//go:build updater_testkeys

package verify

func init() {
	TestBuild = true
	cosignRequired = false
}
