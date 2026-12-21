#include "tools/registry.hpp"

namespace dog {

void ToolRegistry::add(std::string name, std::string description, dog::json params_schema,
                       Executor exec) {
  entries_.push_back({std::move(name), std::move(description), std::move(params_schema),
                       std::move(exec)});
}

dog::json ToolRegistry::tools_array() const {
  dog::json arr = dog::json::array();
  for (auto& e : entries_) {
    dog::json fn = {{"name", e.name},
                         {"description", e.description},
                         {"parameters", e.params}};
    arr.push_back({{"type", "function"}, {"function", fn}});
  }
  return arr;
}

std::string ToolRegistry::dispatch(const std::string& name, const dog::json& args,
                                   std::vector<ImagePart>* images) const {
  for (auto& e : entries_) {
    if (e.name == name) return e.exec(args, images);
  }
  return "error: unknown tool: " + name;
}

bool ToolRegistry::known(const std::string& name) const {
  for (auto& e : entries_)
    if (e.name == name) return true;
  return false;
}

}  // namespace dog
