package agent

import (
	"archive/zip"
	"bufio"
	"bytes"
	"encoding/binary"
	"errors"
	"io"
	"io/fs"
	"sort"
)

// The layout of a .zip, read from its central directory alone, as the
// server checks it (backend/app/archives.py, _require_entries_apart): every
// entry must have bytes of its own. archive/zip doesn't say where an
// entry's local header is, so the central directory is read here too, and
// its entries must be archive/zip's (the same names and compressed sizes,
// in the same order), or the archive is unreadable.

var (
	errZipEntriesOverlap = errors.New("the archive's entries overlap")
	errZipDirectory      = errors.New("the archive's central directory can't be read")
	errZipHeaderName     = errors.New("a member's local header names another member")
)

var (
	zipCentralSignature = []byte("PK\x01\x02")
	zipLocalSignature   = []byte("PK\x03\x04")
)

const (
	zipCentralHeaderLength = 46
	zipLocalHeaderLength   = 30
	zip64ExtraID           = 0x0001
)

// zipCentralEntry is where an entry of the central directory says its
// member is: the offset of its local header in the file, its name's length
// and its compressed size.
type zipCentralEntry struct {
	headerOffset int64
	nameLength   int64
	compressed   uint64
}

// readZipError keeps an I/O error from the file itself and a cancelled
// command as they are, and makes any other read error errZipDirectory.
func readZipError(err error) error {
	var ioErr *fs.PathError
	if errors.As(err, &ioErr) || errors.Is(err, errCancelled) {
		return err
	}
	return errZipDirectory
}

// zipDirectory is where the central directory of the .zip r (of size
// bytes) starts and how many bytes it takes, and how far the archive's
// offsets are shifted (bytes before the archive), as both zipfile on the
// server and archive/zip here read them; an archive the two would read
// differently is unreadable.
func zipDirectory(r io.ReaderAt, size int64) (start, length, base int64, err error) {
	endOffset, end, ok := findZipEnd(r, size)
	if !ok {
		return 0, 0, 0, errZipDirectory
	}
	endEntries := binary.LittleEndian.Uint16(end[10:])
	endSize := uint64(binary.LittleEndian.Uint32(end[12:]))
	endStart := uint64(binary.LittleEndian.Uint32(end[16:]))
	record, locator, present, ok := findZip64End(r, endOffset)
	if present && !ok {
		return 0, 0, 0, errZipDirectory
	}
	recordOffset := endOffset - zip64LocatorLength - zip64EndRecordLength

	// zipfile: the ZIP64 record whenever there is a locator.
	pySize, pyStart, pyLocation := endSize, endStart, endOffset
	if present {
		pySize = binary.LittleEndian.Uint64(record[40:])
		pyStart = binary.LittleEndian.Uint64(record[48:])
		pyLocation = recordOffset
	}
	// archive/zip: the ZIP64 record the locator points at, only when the
	// end record's fields are at their maximum and the locator names disk
	// 0 of 1.
	goSize, goStart, goLocation := endSize, endStart, endOffset
	maxed := endEntries == 0xFFFF || endSize == 0xFFFFFFFF || endStart == 0xFFFFFFFF
	if maxed && present && binary.LittleEndian.Uint32(locator[4:]) == 0 && binary.LittleEndian.Uint32(locator[16:]) == 1 {
		if binary.LittleEndian.Uint64(locator[8:]) != uint64(recordOffset) { // #nosec G115 -- the record was read there, so not negative
			return 0, 0, 0, errZipDirectory
		}
		goSize, goStart, goLocation = pySize, pyStart, pyLocation
	}
	if pySize != goSize || pyStart != goStart || pySize > uint64(size) || pyStart > uint64(size) { // #nosec G115 -- findZipEnd refuses a negative size
		return 0, 0, 0, errZipDirectory
	}
	pyBase := pyLocation - int64(pySize) - int64(pyStart) // #nosec G115 -- both at most size, checked above
	goBase := goLocation - int64(goSize) - int64(goStart) // #nosec G115 -- equal to pySize and pyStart, at most size
	// archive/zip reads the directory where the end record says when a
	// central header is there, whatever bytes come before the archive.
	if goBase > 0 && centralHeaderAt(r, int64(goStart)) { // #nosec G115 -- at most size, checked above
		goBase = 0
	}
	if pyBase != goBase {
		return 0, 0, 0, errZipDirectory
	}
	start = int64(pyStart) + pyBase // #nosec G115 -- at most size, checked above
	if start < 0 || start >= size {
		return 0, 0, 0, errZipDirectory
	}
	return start, int64(pySize), pyBase, nil // #nosec G115 -- at most size, checked above
}

func centralHeaderAt(r io.ReaderAt, offset int64) bool {
	head := make([]byte, zipCentralHeaderLength)
	if _, err := r.ReadAt(head, offset); err != nil {
		return false
	}
	return bytes.Equal(head[:4], zipCentralSignature)
}

// zipCentralEntries reads the central directory of the .zip r (of size
// bytes), whose entries archive/zip read as files, and refuses it unless
// every entry has bytes of its own: an entry takes at least its local
// header's fixed part, its name and its compressed data from its header
// offset (the local header's extra field only adds to that); taken in
// header-offset order, none may start before the one before it ends (two
// at the same offset included), and the last must end by the central
// directory. No local header is read. Otherwise an entry the rules show
// could point inside the data of one they hide, at a local header forged
// with its name, and serve the hidden member's bytes under the visible
// name. The entries are returned in the order of files.
func zipCentralEntries(r io.ReaderAt, size int64, files []*zip.File) ([]zipCentralEntry, error) {
	start, length, base, err := zipDirectory(r, size)
	if err != nil {
		return nil, err
	}
	reader := bufio.NewReaderSize(io.NewSectionReader(r, start, size-start), 64<<10)
	entries := make([]zipCentralEntry, 0, len(files))
	head := make([]byte, zipCentralHeaderLength)
	read := int64(0)
	for _, file := range files {
		if _, err := io.ReadFull(reader, head); err != nil {
			return nil, readZipError(err)
		}
		if !bytes.Equal(head[:4], zipCentralSignature) {
			return nil, errZipDirectory
		}
		compressed := uint64(binary.LittleEndian.Uint32(head[20:]))
		uncompressed := binary.LittleEndian.Uint32(head[24:])
		nameLength := int(binary.LittleEndian.Uint16(head[28:]))
		extraLength := int(binary.LittleEndian.Uint16(head[30:]))
		commentLength := int(binary.LittleEndian.Uint16(head[32:]))
		offset := uint64(binary.LittleEndian.Uint32(head[42:]))
		rest := make([]byte, nameLength+extraLength+commentLength)
		if _, err := io.ReadFull(reader, rest); err != nil {
			return nil, readZipError(err)
		}
		read += int64(zipCentralHeaderLength + len(rest))
		// The ZIP64 values, in archive/zip's order, from the first ZIP64
		// field that has them.
		needUncompressed := uncompressed == 0xFFFFFFFF
		needCompressed := compressed == 0xFFFFFFFF
		needOffset := offset == 0xFFFFFFFF
		for extra := rest[nameLength : nameLength+extraLength]; len(extra) >= 4; {
			tag := binary.LittleEndian.Uint16(extra)
			fieldLength := int(binary.LittleEndian.Uint16(extra[2:]))
			extra = extra[4:]
			if len(extra) < fieldLength {
				break
			}
			field := extra[:fieldLength]
			extra = extra[fieldLength:]
			if tag != zip64ExtraID {
				continue
			}
			for _, need := range []*bool{&needUncompressed, &needCompressed, &needOffset} {
				if !*need {
					continue
				}
				*need = false
				if len(field) < 8 {
					return nil, errZipDirectory
				}
				value := binary.LittleEndian.Uint64(field)
				field = field[8:]
				switch need {
				case &needCompressed:
					compressed = value
				case &needOffset:
					offset = value
				}
			}
		}
		if string(rest[:nameLength]) != file.Name || compressed != file.CompressedSize64 || offset > uint64(size) { // #nosec G115 -- zipDirectory accepted size, so not negative
			return nil, errZipDirectory
		}
		entries = append(entries, zipCentralEntry{
			headerOffset: base + int64(offset), // #nosec G115 -- at most size, checked above
			nameLength:   int64(nameLength),
			compressed:   compressed,
		})
	}
	// zipfile reads exactly the directory's length of entries.
	if read != length {
		return nil, errZipDirectory
	}
	order := make([]int, len(entries))
	for i := range order {
		order[i] = i
	}
	sort.Slice(order, func(a, b int) bool { return entries[order[a]].headerOffset < entries[order[b]].headerOffset })
	previousEnd := int64(-1)
	for _, i := range order {
		e := entries[i]
		if e.headerOffset < previousEnd || e.compressed > uint64(size) { // #nosec G115 -- zipDirectory accepted size, so not negative
			return nil, errZipEntriesOverlap
		}
		previousEnd = e.headerOffset + zipLocalHeaderLength + e.nameLength + int64(e.compressed) // #nosec G115 -- at most size, checked above
	}
	if previousEnd > start {
		return nil, errZipEntriesOverlap
	}
	return entries, nil
}

// requireLocalHeaderName refuses the member file, whose central entry is
// e, unless its local header is at e's offset, names it with the same
// bytes as the central directory (as zipfile does on the server), and is
// the header archive/zip reads its data after.
func requireLocalHeaderName(r io.ReaderAt, e zipCentralEntry, file *zip.File) error {
	head := make([]byte, zipLocalHeaderLength)
	if _, err := r.ReadAt(head, e.headerOffset); err != nil {
		return localHeaderError(err)
	}
	if !bytes.Equal(head[:4], zipLocalSignature) {
		return errZipHeaderName
	}
	nameLength := int64(binary.LittleEndian.Uint16(head[26:]))
	extraLength := int64(binary.LittleEndian.Uint16(head[28:]))
	name := make([]byte, nameLength)
	if _, err := r.ReadAt(name, e.headerOffset+zipLocalHeaderLength); err != nil {
		return localHeaderError(err)
	}
	if string(name) != file.Name {
		return errZipHeaderName
	}
	dataOffset, err := file.DataOffset()
	if err != nil {
		return localHeaderError(err)
	}
	if dataOffset != e.headerOffset+zipLocalHeaderLength+nameLength+extraLength {
		return errZipHeaderName
	}
	return nil
}

// localHeaderError keeps an I/O error from the file itself and a cancelled
// command as they are; any other error reading a local header (the file
// ending before it) makes the member unreadable.
func localHeaderError(err error) error {
	var ioErr *fs.PathError
	if errors.As(err, &ioErr) || errors.Is(err, errCancelled) {
		return err
	}
	return &archiveUnreadableError{err}
}
