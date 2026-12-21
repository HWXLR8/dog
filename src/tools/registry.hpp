#pragma once
#include <functional>
#include <string>
#include <vector>
#include "json/json.hpp"

namespace dog {

// An image to send to the model as an OpenAI `image_url` content part.
// `data` is raw image bytes (PNG/JPEG/...); the harness base64-encodes it.
struct ImagePart {
  std::string mime;
  std::string data;
  std::string path;  // source path, for display
};

// A registry of tools. Each tool is an OpenAI function schema plus an executor.
class ToolRegistry {
public:
  // Executors may append produced images to `images` (null allowed).
  using Executor = std::function<std::string(const dog::json&, std::vector<ImagePart>*)>;

  void add(std::string name, std::string description, dog::json params_schema,
           Executor exec);

  // Build the OpenAI "tools" array.
  dog::json tools_array() const;

  // Execute a tool by name. Text result returned; produced images appended to
  // `images` when non-null.
  std::string dispatch(const std::string& name, const dog::json& args,
                       std::vector<ImagePart>* images = nullptr) const;

  bool known(const std::string& name) const;

private:
  struct Entry {
    std::string name;
    std::string description;
    dog::json params;
    Executor exec;
  };
  std::vector<Entry> entries_;
};

}  // namespace dog
