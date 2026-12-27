// Package jsonstrict reads JSON more strictly than encoding/json: object
// keys must be exactly those the destination type names (encoding/json
// also takes them in other cases), a key may appear once in each object
// (encoding/json keeps the last), and only one value is read.
package jsonstrict

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"reflect"
	"strings"
	"sync"
)

// maxDepth is how deeply objects and arrays may nest.
const maxDepth = 32

// Decode reads raw, exactly one JSON value, into v, a non-nil pointer. Each
// object of a struct type may hold only the keys of that struct's json tags,
// each once and spelt exactly; any other object, each key once. The error
// never repeats raw.
func Decode(raw []byte, v any) error {
	target := reflect.TypeOf(v)
	if target == nil || target.Kind() != reflect.Pointer || reflect.ValueOf(v).IsNil() {
		return errors.New("jsonstrict: the destination must be a non-nil pointer")
	}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()
	if err := walk(decoder, target.Elem(), 0); err != nil {
		return err
	}
	if _, err := decoder.Token(); !errors.Is(err, io.EOF) {
		return errors.New("more than one JSON value")
	}
	exact := json.NewDecoder(bytes.NewReader(raw))
	exact.DisallowUnknownFields()
	if err := exact.Decode(v); err != nil {
		return errors.New("the JSON value doesn't fit its type")
	}
	return nil
}

// walk reads one value, whose destination is of type t (nil: any).
func walk(decoder *json.Decoder, t reflect.Type, depth int) error {
	if depth > maxDepth {
		return errors.New("the JSON value nests too deeply")
	}
	token, err := decoder.Token()
	if err != nil {
		return errors.New("not valid JSON")
	}
	delim, ok := token.(json.Delim)
	if !ok {
		return nil
	}
	t = deref(t)
	switch delim {
	case '{':
		fields, elem := objectOf(t)
		seen := map[string]bool{}
		for decoder.More() {
			token, err := decoder.Token()
			if err != nil {
				return errors.New("not valid JSON")
			}
			key, _ := token.(string)
			if seen[key] {
				return errors.New("a key appears twice in an object")
			}
			seen[key] = true
			child := elem
			if fields != nil {
				field, known := fields[key]
				if !known {
					return errors.New("an object has a key its type doesn't name")
				}
				child = field
			}
			if err := walk(decoder, child, depth+1); err != nil {
				return err
			}
		}
	case '[':
		var elem reflect.Type
		if t != nil && (t.Kind() == reflect.Slice || t.Kind() == reflect.Array) {
			elem = t.Elem()
		}
		for decoder.More() {
			if err := walk(decoder, elem, depth+1); err != nil {
				return err
			}
		}
	}
	if _, err := decoder.Token(); err != nil {
		return errors.New("not valid JSON")
	}
	return nil
}

func deref(t reflect.Type) reflect.Type {
	for t != nil && t.Kind() == reflect.Pointer {
		t = t.Elem()
	}
	return t
}

var unmarshaler = reflect.TypeFor[json.Unmarshaler]()

// objectOf is what an object read into t may hold: the keys of a struct and
// their types, or nil for any key, with the type of the values of a map.
func objectOf(t reflect.Type) (map[string]reflect.Type, reflect.Type) {
	if t == nil || t.Implements(unmarshaler) || reflect.PointerTo(t).Implements(unmarshaler) {
		return nil, nil
	}
	switch t.Kind() {
	case reflect.Struct:
		return keysOf(t), nil
	case reflect.Map:
		return nil, t.Elem()
	}
	return nil, nil
}

// keys caches the keys of each struct type, from its json tags.
var keys sync.Map

func keysOf(t reflect.Type) map[string]reflect.Type {
	if cached, ok := keys.Load(t); ok {
		return cached.(map[string]reflect.Type)
	}
	found := map[string]reflect.Type{}
	addKeys(t, found)
	keys.Store(t, found)
	return found
}

func addKeys(t reflect.Type, found map[string]reflect.Type) {
	for i := range t.NumField() {
		field := t.Field(i)
		tag := field.Tag.Get("json")
		if tag == "-" {
			continue
		}
		name, _, _ := strings.Cut(tag, ",")
		if field.Anonymous && name == "" && deref(field.Type).Kind() == reflect.Struct {
			addKeys(deref(field.Type), found)
			continue
		}
		if !field.IsExported() {
			continue
		}
		if name == "" {
			name = field.Name
		}
		found[name] = field.Type
	}
}
