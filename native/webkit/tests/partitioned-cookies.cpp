// Build against the patched WebCore/platform/network/soup and libsoup-3.0, sqlite3.
#include "PartitionedCookieStore.h"
#include <cassert>
#include <string>

using Store = WebCore::PartitionedCookieStore;
using Result = Store::Result;
static const char* a = "https://first.test";
static const char* b = "https://second.test";
static const char* target = "https://frame.embed.test/sub/file";

static auto put(Store& store, const char* top, const std::string& pair, bool script = true, const char* url = target, const char* policy = "; SameSite=None")
{
    auto field = pair + policy + "; pArTiTiOnEd";
    g_autoptr(GUri) uri = g_uri_parse(url, G_URI_FLAGS_NONE, nullptr);
    g_autoptr(SoupCookie) cookie = soup_cookie_parse(field.c_str(), uri);
    return store.set(top, "embed.test", uri, cookie, script, Store::Attributes(field.c_str()), false);
}

static std::string get(Store& store, const char* top, bool http = false, const char* url = target)
{
    g_autoptr(GUri) uri = g_uri_parse(url, G_URI_FLAGS_NONE, nullptr);
    std::string result;
    store.lookup(top, uri, http, false, false, [&](SoupCookie* cookie) {
        if (!result.empty())
            result += "; ";
        result += std::string(soup_cookie_get_name(cookie)) + "=" + soup_cookie_get_value(cookie);
    });
    return result;
}

int main(int argc, char** argv)
{
    assert(argc == 2);
    assert(Store::Attributes("x=1;  pArTiTioNeD = true; Secure; Path = / ").partitioned);
    assert(!Store::Attributes("Partitioned=1; unavailable=Partitioned").partitioned);
    {
        Store store;
        assert(!store.secondsToExpiry());
        assert(put(store, a, "short=1; Secure; Max-Age=1") == Result::Added);
        assert(store.secondsToExpiry() == 1);
        g_usleep(1100000);
        assert(get(store, a).empty());
        int events = 0;
        auto expired = [&](const char* top, const char*, SoupCookie* cookie, bool script) {
            assert(script && !strcmp(top, a) && !strcmp(soup_cookie_get_name(cookie), "short"));
            ++events;
        };
        store.expire(expired);
        store.expire(expired);
        assert(events == 1 && !store.secondsToExpiry());
    }
    {
        Store store(argv[1]);
        assert(put(store, a, "p=v; Secure; Path=/") == Result::Added);
        assert(put(store, a, "p=new; Secure; Path=/; Max-Age=3000000") == Result::Added);
        assert(get(store, a) == "p=new");
        assert(get(store, b).empty() && get(store, "http://first.test").empty());
        assert(get(store, a, true, "https://other.test/").empty());
        assert(get(store, a, true, "https://child.frame.embed.test/").empty());
        assert(put(store, a, "missing=top; Secure") == Result::Added);
        assert(put(store, "", "missing=top; Secure") == Result::Rejected);
        assert(put(store, a, "missing=; Secure; Max-Age=0") == Result::Deleted);
        assert(get(store, a, true, "http://frame.embed.test/sub/file").empty());
        assert(put(store, b, "p=separate; Secure; Path=/") == Result::Added);
        assert(get(store, b) == "p=separate");
        assert(put(store, a, "x=v") == Result::Rejected);
        assert(put(store, a, "x=v; Secure", true, "http://frame.embed.test/") == Result::Rejected);
        assert(put(store, a, "__Host-x=v; Secure") == Result::Rejected);
        assert(put(store, a, "__Host-x=v; Path=/; Domain=embed.test; Secure") == Result::Rejected);
        assert(put(store, a, "__Host-x=v; Path=/; Secure") == Result::Added);
        assert(put(store, a, "__Host-x=; Path=/; Secure; Max-Age=0") == Result::Deleted);
        assert(put(store, a, "d=1; Domain=embed.test; Secure; Path=/sub") == Result::Added);
        assert(get(store, a, false, "https://child.embed.test/sub/a") == "d=1");
        assert(get(store, a, false, "https://child.embed.test/submarine").empty());
        assert(put(store, a, "h=private; Secure; HttpOnly; Path=/; Max-Age=3000000", false) == Result::Added);
        assert(put(store, a, "h=public; Secure; Path=/") == Result::Rejected);
        assert(get(store, a).find("h=") == std::string::npos);
        assert(get(store, a, true).ends_with("h=private"));
        assert(put(store, b, "z=" + std::string(4096, 'x') + "; Secure") == Result::Rejected);
        for (int i = 0; i < 3; ++i)
            assert(put(store, b, "z" + std::to_string(i) + "=" + std::string(4000, 'x') + "; Secure") == Result::Added);
        // 10 KiB for a pair of sites: the oldest made room, the other pair kept its own
        assert(get(store, b).find("p=separate") == std::string::npos && get(store, b).find("z0=") == std::string::npos);
        assert(get(store, b).find("z1=") != std::string::npos && get(store, b).find("z2=") != std::string::npos);
        assert(get(store, a).find("p=new") != std::string::npos);
    }
    {
        // a cookie that names no policy is not a Lax one: a frame of another site keeps and sends it
        Store store;
        assert(put(store, a, "plain=1; Secure", true, target, "") == Result::Added);
        assert(put(store, a, "lax=1; Secure", true, target, "; SameSite=Lax") == Result::Rejected);
        assert(put(store, a, "strict=1; Secure", true, target, "; sameSite = Strict") == Result::Rejected);
        assert(get(store, a) == "plain=1");
    }
    {
        // 180 cookies for a pair, 3000 in all: the oldest go; a script does not replace an HttpOnly cookie that way
        Store store;
        assert(put(store, a, "kept=1; Secure; HttpOnly", false) == Result::Added);
        for (int i = 0; i < 179; ++i)
            assert(put(store, a, "c" + std::to_string(i) + "=; Secure") == Result::Added);
        auto count = [&](const char* top) { int n = 0; store.visit(top, [&](auto*, auto*, SoupCookie*, bool) { ++n; }); return n; };
        assert(count(a) == 180 && put(store, a, "kept=2; Secure") == Result::Rejected && count(a) == 180);
        assert(put(store, a, "one=more; Secure") == Result::Added && count(a) == 180);
        assert(get(store, a, true).find("kept=") == std::string::npos && get(store, a).find("one=more") != std::string::npos);
        for (int site = 0; site < 17; ++site) {
            for (int i = 0; i < 180; ++i)
                assert(put(store, ("https://t" + std::to_string(site) + ".test").c_str(), "c" + std::to_string(i) + "=; Secure") == Result::Added);
        }
        assert(count(nullptr) == 3000 && !count(a) && put(store, a, "back=1; Secure") == Result::Added && count(a) == 1);
    }
    {
        Store store(argv[1]);
        assert(get(store, a) == "p=new");
        assert(get(store, a, true) == "p=new; h=private");
        assert(get(store, b).empty());
        store.visit(a, [](auto*, auto*, SoupCookie* cookie, bool script) {
            auto remaining = g_date_time_to_unix(soup_cookie_get_expires(cookie)) - g_get_real_time() / G_USEC_PER_SEC;
            assert(script ? remaining <= 604800 && remaining > 604700 : remaining > 604800);
        });
        store.clearSince(0);
    }
    Store cleared(argv[1]);
    assert(get(cleared, a, true).empty());
}
