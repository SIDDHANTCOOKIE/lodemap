import textwrap

import pytest

from lodemap import index as ix
from lodemap.index import Index, lang_for, parse_file

C_HEADER = """\
#ifndef RAC_CORE_H
#define RAC_CORE_H
#define RAC_MAX_LEN 256
#define RAC_MIN(a, b) ((a) < (b) ? (a) : (b))

#ifdef __cplusplus
extern "C" {
#endif

typedef int rac_result_t;
typedef struct rac_ctx rac_ctx_t;
typedef rac_result_t (*rac_progress_fn)(float pct, void* user);

/** Engine configuration. */
typedef struct rac_config {
    int threads;
    const char* model;
} rac_config_t;

struct rac_buf { int len; char* data; };
enum rac_mode { RAC_MODE_A, RAC_MODE_B };
union rac_val { int i; float f; };

/** Create a context. */
RAC_API rac_result_t rac_create(const rac_config_t* cfg, rac_ctx_t** out);
RAC_API void rac_destroy(rac_ctx_t* ctx);
const char* rac_version(void);
void rac_set_mode(enum rac_mode m);

#ifdef __cplusplus
}
#endif
#endif
"""

C_SOURCE = """\
#include "core.h"

static int helper(int x) { return x * 2; }

rac_result_t rac_create(const rac_config_t* cfg, rac_ctx_t** out) {
    int local_fn(int);
    return helper(cfg->threads);
}
"""

CPP_SOURCE = """\
#pragma once
#include <string>

namespace rac {
class Base;

class Engine : public Base {
 public:
  Engine();
  ~Engine();
  int run(const std::string& prompt);
  static Engine* create();
  int size() const { return n_; }
 private:
  int n_ = 0;
};

struct Options { int threads; };
enum class Mode { Fast, Slow };
using Callback = void (*)(int);

int Engine::run(const std::string& prompt) {
  std::string copy(prompt);
  return helper(copy);
}

Engine* Engine::create() { return new Engine(); }
}  // namespace rac
"""

OBJC_SOURCE = """\
#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

@protocol Greeter <NSObject>
- (NSString *)greet:(NSString *)name;
@end

typedef NS_ENUM(NSInteger, Mood) { MoodHappy, MoodSad };

@interface Person : NSObject <Greeter>
- (instancetype)initWithName:(NSString *)name age:(NSInteger)age;
+ (double)levelFromSamples:(const float *)samples count:(NSInteger)count;
@end

static int clamp(int v) { return v < 0 ? 0 : v; }

@implementation Person
- (instancetype)initWithName:(NSString *)name age:(NSInteger)age {
  self = [super init];
  clamp((int)age);
  return self;
}
- (NSString *)greet:(NSString *)name { return name; }
@end

NS_ASSUME_NONNULL_END
"""


def parse(tmp_path, name, code):
    path = tmp_path / name
    path.write_text(textwrap.dedent(code), newline="\n")
    src = path.read_bytes()
    lang = lang_for(name, src)
    syms, refs = parse_file(src, lang)
    return lang, syms, refs


def by_key(syms):
    return {(s.qname, s.kind): s for s in syms}


def test_header_sniffing_objc_cpp_c():
    assert lang_for("a.h", b"#import <Foundation/Foundation.h>\n") == "objc"
    assert lang_for("a.h", b"// x\n@interface Foo : NSObject\n@end\n") == "objc"
    assert lang_for("a.h", b"/* see @interface docs */\nint f(void);\n") == "c"
    assert lang_for("a.h", b"namespace x { class A {}; }") == "cpp"
    assert lang_for("a.h", C_HEADER.encode()) == "c"  # extern "C" guards are a C idiom
    assert lang_for("a.m", b"") == "objc" and lang_for("a.mm", b"") == "objc"


def test_c_header_prototypes_types_macros(tmp_path):
    lang, found, _ = parse(tmp_path, "core.h", C_HEADER)
    syms = by_key(found)
    assert lang == "c"
    for name in ("rac_create", "rac_destroy", "rac_version", "rac_set_mode"):
        assert (name, "function") in syms
    assert syms[("rac_create", "function")].sig == "rac_result_t rac_create(const rac_config_t* cfg, rac_ctx_t** out)"
    assert "Create a context." in syms[("rac_create", "function")].doc
    for name in ("rac_result_t", "rac_ctx_t", "rac_progress_fn", "rac_config_t"):
        assert (name, "type") in syms
    cfg = syms[("rac_config_t", "type")]
    assert (cfg.start, cfg.end) == (15, 18)
    assert ("rac_buf", "class") in syms and ("rac_val", "class") in syms
    assert ("rac_mode", "type") in syms
    # typedef struct tag {...} name_t is one symbol; `enum rac_mode m` is a use, not a definition.
    names = [s.qname for s in found]
    assert "rac_config_t.rac_config" not in names and names.count("rac_mode") == 1
    assert ("RAC_MAX_LEN", "macro") in syms and ("RAC_MIN", "macro") in syms
    assert syms[("RAC_MIN", "macro")].end == 4
    assert "RAC_CORE_H" not in names  # include guard


def test_c_source_definitions_dedupe_and_calls(tmp_path):
    _, found, refs = parse(tmp_path, "core.c", C_SOURCE)
    syms = by_key(found)
    assert len(found) == 2 and set(syms) == {("helper", "function"), ("rac_create", "function")}
    create = syms[("rac_create", "function")]
    assert (create.start, create.end) == (5, 8)  # the whole definition, not just the declarator
    assert ("helper", 7, "call") in {(n, ln, k) for n, ln, k, _ in refs}


def test_cpp_class_namespace_out_of_line(tmp_path):
    lang, found, refs = parse(tmp_path, "engine.cpp", CPP_SOURCE)
    syms = by_key(found)
    assert lang == "cpp"
    assert ("rac", "module") in syms
    assert ("rac.Engine", "class") in syms and ("rac.Base", "class") not in syms
    for m in ("Engine", "~Engine", "run", "create", "size"):
        assert (f"rac.Engine.{m}", "method") in syms
    assert ("rac.Options", "class") in syms and ("rac.Mode", "type") in syms
    assert ("rac.Callback", "type") in syms
    # Out-of-line definitions: name is the method, qualified by the declarator's scope.
    run = [s for s in found if s.qname == "rac.Engine.run" and s.start == 22]
    assert run and run[0].name == "run" and run[0].end == 25
    assert [s for s in found if s.qname == "rac.Engine.create" and s.start == 27]
    assert not any(s.name == "copy" for s in found)  # local `std::string copy(x);`
    assert ("helper", 24, "call") in {(n, ln, k) for n, ln, k, _ in refs}


def test_objc_interface_implementation_protocol(tmp_path):
    lang, found, refs = parse(tmp_path, "Person.m", OBJC_SOURCE)
    syms = by_key(found)
    assert lang == "objc"
    assert ("Greeter", "interface") in syms and ("Greeter.greet", "method") in syms
    assert ("Mood", "type") in syms
    assert ("clamp", "function") in syms
    people = [s for s in found if s.qname == "Person"]
    assert {s.sig for s in people} == {"@interface Person : NSObject <Greeter>", "@implementation Person"}
    init = [s for s in found if s.qname == "Person.initWithName"]
    assert len(init) == 2 and max(s.end for s in init) == 23
    assert "levelFromSamples:(const float *)samples count:(NSInteger)count" in \
        syms[("Person.levelFromSamples", "method")].sig
    calls = {(n, ln) for n, ln, k, _ in refs if k == "call"}
    assert ("init", 20) in calls and ("clamp", 21) in calls


def test_index_picks_up_c_family(tmp_path):
    files = {"include/core.h": C_HEADER, "src/core.c": C_SOURCE, "src/engine.cpp": CPP_SOURCE,
             "ios/Person.h": "#import <Foundation/Foundation.h>\n@interface Person : NSObject\n@end\n",
             "ios/Person.m": OBJC_SOURCE}
    for rel, code in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(code, newline="\n")
    idx = Index(tmp_path)
    idx.refresh()
    langs = dict(idx.db.execute("SELECT path, lang FROM files"))
    assert langs == {"include/core.h": "c", "src/core.c": "c", "src/engine.cpp": "cpp",
                     "ios/Person.h": "objc", "ios/Person.m": "objc"}
    q = {r[0] for r in idx.db.execute("SELECT qname FROM symbols")}
    assert {"rac_create", "rac.Engine.run", "Person.initWithName", "RAC_MIN"} <= q
    idx.db.close()


@pytest.mark.parametrize("lang", ["c", "cpp", "objc"])
def test_supplementary_queries_compile_fully(lang):
    import tree_sitter as ts
    import tree_sitter_language_pack as tslp

    extra = (ix.QUERY_DIR / f"{lang}.scm").read_text()
    n_extra = ts.Query(tslp.get_language(lang), extra).pattern_count
    stock = tslp.get_tags_query(lang) or ""
    n_stock = ts.Query(tslp.get_language(lang), stock).pattern_count if stock else 0
    assert ix._query(lang).pattern_count == n_stock + n_extra


def test_bad_supplementary_pattern_is_dropped(tmp_path, monkeypatch):
    (tmp_path / "c.scm").write_text("(no_such_node) @definition.function\n\n"
                                    "(preproc_def name: (identifier) @name value: (_)) @definition.macro\n")
    monkeypatch.setattr(ix, "QUERY_DIR", tmp_path)
    monkeypatch.setattr(ix, "_queries", {})
    syms, _ = parse_file(b"#define X 1\nint f(void) { return 0; }\n", "c")
    assert {(s.name, s.kind) for s in syms} >= {("X", "macro"), ("f", "function")}
