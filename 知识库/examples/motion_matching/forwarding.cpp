#include <cassert>
#include <string>
#include <utility>
#include <vector>

int Category(const std::string&) { return 1; }
int Category(std::string&&) { return 2; }

template<class Value>
int ForwardCategory(Value&& value)
{
    return Category(std::forward<Value>(value));
}

int main()
{
    std::string existing = "asset";
    const std::string constant = "constant";
    assert(ForwardCategory(existing) == 1);
    assert(ForwardCategory(std::string("asset")) == 2);
    assert(ForwardCategory(constant) == 1);
    std::string&& named = std::string("temporary");
    assert(Category(named) == 1);
    assert(Category(std::move(named)) == 2);
    std::vector<std::string> assets;
    assets.reserve(2);
    assets.emplace_back(3, 'a');
    assets.push_back(std::string(3, 'b'));
    assert(assets[0] == "aaa" && assets[1] == "bbb");
}
