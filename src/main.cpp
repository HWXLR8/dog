#include <atomic>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <thread>
#include <unistd.h>
#include "agent/loop.hpp"
#include "config/config.hpp"
#include "mcp/mcp.hpp"
#include "tools/ask_user.hpp"
#include "tools/task.hpp"
#include "tools/tools.hpp"
#include "ui/ui.hpp"
#include "util.hpp"

namespace {

// Loads the agent's system prompt from an external file (default "SYSTEM.md").
// Falls back to a minimal built-in prompt if the file can't be read, so the
// dog still starts with a usable (if sparse) instruction set.
std::string read_system_file(const std::string& path) {
  std::ifstream f(path);
  if (!f) {
    std::cerr << "warning: could not read system prompt file '" << path
              << "'; using built-in fallback\n";
    return "You are a minimal, practical coding agent running in a terminal on Linux.";
  }
  std::ostringstream ss;
  ss << f.rdbuf();
  return ss.str();
}

std::string read_agents_file() {
  std::ifstream f("AGENTS.md");
  if (!f.good()) return "";
  std::ostringstream ss;
  ss << f.rdbuf();
  return ss.str();
}

void print_usage() {
  std::cout << "usage: dog [options] [prompt]\n"
            << "  (no prompt)      interactive session\n"
            << "  \"prompt\"         one-shot headless run\n"
            << "  --plan           start in plan mode\n"
            << "  --safe           disable all tools (no tool is run)\n"
            << "  -c, --config F   config file (default ~/.config/dog/dog.json)\n"
            << "  -h, --help       this help\n";
}

// Pull image attachments out of a line. A token starting with '@' that names an
// existing image file (e.g. @img.png, @/tmp/screenshot.jpg) is turned into an
// ImagePart and removed from the text. The returned text is what the model reads
// as the user's words.
std::vector<dog::ImagePart> extract_image_attachments(std::string& text) {
  std::vector<dog::ImagePart> parts;
  std::string out;
  size_t i = 0;
  auto push = [&](const std::string& tok) {
    std::string p = tok;
    if (!p.empty() && p[0] == '@') p = p.substr(1);
    p = dog::util::expand_home(p);
    if (dog::util::is_image_file(p)) {
      std::ifstream f(p, std::ios::binary);
      if (!f.good()) {
        std::cout << "\x1b[2m(image not readable: " << p << ")\x1b[0m\n";
        return;
      }
      std::ostringstream ss;
      ss << f.rdbuf();
      std::string data = ss.str();
      if (data.empty()) {
        std::cout << "\x1b[2m(image is empty: " << p << ")\x1b[0m\n";
        return;
      }
      std::string mime = dog::util::sniff_image_mime(data);
      if (mime.empty()) mime = dog::util::mime_from_path(p);
      if (!mime.empty()) {
        dog::ImagePart ip;
        ip.mime = mime;
        ip.data = std::move(data);
        ip.path = p;
        parts.push_back(std::move(ip));
      }
    }
  };
  while (i < text.size()) {
    char c = text[i];
    if (c == ' ') {
      size_t j = i;
      while (j < text.size() && text[j] == ' ') j++;
      out.append(text, i, j - i);
      i = j;
    } else if (c == '@') {
      size_t j = i + 1;
      while (j < text.size() && text[j] != ' ') j++;
      push(text.substr(i, j - i));
      i = j;
    } else {
      out.push_back(c);
      i++;
    }
  }
  text = std::move(out);
  return parts;
}

}  // namespace

int main(int argc, char** argv) {
  std::string config_path = dog::Config::default_config_path();
  std::string one_shot;
  bool plan = false;
  bool safe = false;
  for (int i = 1; i < argc; ++i) {
    std::string a = argv[i];
    if (a == "--help" || a == "-h") {
      print_usage();
      return 0;
    } else if (a == "--plan") {
      plan = true;
    } else if (a == "--safe") {
      safe = true;
    } else if (a == "--config" || a == "-c") {
      if (i + 1 < argc)
        config_path = argv[++i];
      else {
        std::cerr << "error: --config needs a path\n";
        return 2;
      }
    } else if (!a.empty() && a[0] != '-') {
      one_shot = a;
      break;
    } else {
      std::cerr << "error: unknown option: " << a << "\n";
      return 2;
    }
  }

  bool interactive = one_shot.empty();
  dog::Config cfg = dog::Config::load(config_path);
  cfg.safe_mode = safe;
  if (safe) plan = false;  // safe mode supersedes plan mode

  // The UI owns all rendering; agent/tool/MCP output flows through it.
  dog::Ui screen(cfg, interactive);
  screen.set_safe_mode(safe);
  auto log = [&screen](const std::string& s) { screen.on_system(s); };

  dog::ToolRegistry reg;
  dog::register_core_tools(reg, cfg.skills_dir);
  dog::register_task_tool(reg, cfg, cfg.skills_dir, log);
  dog::register_ask_user_tool(reg, screen, interactive);

  dog::McpRegistry mcp;
  if (!safe) mcp.start(cfg.mcp, reg, log);

  dog::UiCallbacks ui;
  ui.text = [&screen](const std::string& s) { screen.on_text(s); };
  ui.reasoning = [&screen](const std::string& r) { screen.on_reasoning(r); };
  ui.model_start = [&screen]() { screen.on_model_start(); };
  ui.round_end = [&screen]() { screen.on_round_end(); };
  ui.usage = [&screen](long a, long b, long c) { screen.on_usage(a, b, c); };
  ui.status = [&screen](const std::string& s) { screen.on_status(s); };
  ui.images = [&screen](const std::vector<dog::ImagePart>& imgs) { screen.on_images(imgs); };
  ui.tool_start = [&screen](const std::string& n, const std::string& a) {
    screen.on_tool_start(n, a);
  };
  ui.tool_call = [&screen](const std::string& n, const std::string& a, const std::string& r) {
    screen.on_tool_call(n, a, r);
  };
  ui.system = [&screen](const std::string& s) { screen.on_system(s); };
  ui.confirm = [&screen](const std::string& p) { return screen.confirm(p); };

  std::string system_prompt = read_system_file(cfg.system_file);
  std::string agents = read_agents_file();
  if (!agents.empty()) system_prompt += "\n\n# AGENTS.md (repository instructions)\n" + agents;
  dog::AgentLoop agent(cfg, &reg, std::move(system_prompt), plan, std::move(ui));

  if (!interactive) {
    std::string text = one_shot;
    std::vector<dog::ImagePart> attached = extract_image_attachments(text);
    bool ok = agent.run_turn(text, attached.empty() ? nullptr : &attached);
    return ok ? 0 : 1;
  }

  for (;;) {
    std::string line = screen.read_input();
    if (screen.exit_requested()) break;
    std::string t = dog::util::trim(line);
    if (t.empty()) continue;
    if (t == "/exit" || t == "/quit") break;
    if (t == "/help") {
      screen.on_system("commands: /help  /clear  /plan  /safe  /exit");
      continue;
    }
    if (t == "/clear") {
      agent.clear_context();
      screen.clear_transcript();
      screen.on_system("context cleared");
      continue;
    }
    if (t == "/plan") {
      if (agent.in_plan_mode())
        agent.exit_plan_mode();
      else
        agent.enter_plan_mode();
      continue;
    }
    if (t == "/safe") {
      bool on = !agent.in_safe_mode();
      agent.exit_plan_mode();
      agent.set_safe_mode(on);
      screen.set_safe_mode(on);
      continue;
    }
    screen.user_message(t);
    {
      // Extract @-referenced image attachments before the turn; the text keeps
      // only the user's words.
      std::vector<dog::ImagePart> attached = extract_image_attachments(t);
      // Merge in any images pasted via Ctrl-V.
      auto pasted = screen.pop_pending_images();
      if (!pasted.empty()) {
        attached.insert(attached.end(), pasted.begin(), pasted.end());
        screen.on_images(attached);  // transcript confirmation of what the model sees
      }
      // Start each turn with a clear interrupt flag; the UI sets it on Ctrl-C.
      dog::interrupt_flag.store(false);
      std::atomic<bool> done{false};
      std::thread th([&] {
        agent.run_turn(t, attached.empty() ? nullptr : &attached);
        done = true;
      });
      while (!done.load()) {
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
        (void)screen.poll_input();  // absorbs keystrokes; Ctrl-C sets the flag
      }
      th.join();
      screen.on_turn_end();  // turn is done: stop the spinner
      dog::interrupt_flag.store(false);
    }
  }
  return 0;
}
