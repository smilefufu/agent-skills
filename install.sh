#!/usr/bin/env bash
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/smilefufu/agent-skills.git}"
BRANCH="${BRANCH:-main}"
INSTALL_DIR="${INSTALL_DIR:-$HOME/.agent-skills-repo}"
AGENTS_SKILLS_DIR="${AGENTS_SKILLS_DIR:-$HOME/.agents/skills}"
CLAUDE_SKILLS_DIR="${CLAUDE_SKILLS_DIR:-$HOME/.claude/skills}"
NO_CLAUDE_LINK="${NO_CLAUDE_LINK:-0}"

FORCE=0
REQUESTED_SKILLS=()

usage() {
  cat <<'EOF'
Usage: install.sh [--force] [skill-name ...]

Install or update skills from smilefufu/agent-skills into ~/.agents/skills
and symlink them into ~/.claude/skills.

Options:
  --force    Back up and replace any existing non-symlink skill directory
  -h, --help Show this help message

Environment overrides:
  REPO_URL, BRANCH, INSTALL_DIR, AGENTS_SKILLS_DIR, CLAUDE_SKILLS_DIR, NO_CLAUDE_LINK=1
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --force)
      FORCE=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    -*)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
    *)
      REQUESTED_SKILLS+=("$1")
      shift
      ;;
  esac
done

sync_repo() {
  if command -v git >/dev/null 2>&1; then
    if [ -d "$INSTALL_DIR/.git" ]; then
      echo "Updating existing repository at $INSTALL_DIR..."
      git -C "$INSTALL_DIR" fetch origin "$BRANCH"
      git -C "$INSTALL_DIR" checkout "$BRANCH" >/dev/null 2>&1 || true
      git -C "$INSTALL_DIR" pull --ff-only origin "$BRANCH"
      return 0
    fi

    if [ -e "$INSTALL_DIR" ]; then
      if [ "$FORCE" -eq 1 ]; then
        local backup="${INSTALL_DIR}.bak.$(date +%Y%m%d%H%M%S)"
        echo "Backing up existing $INSTALL_DIR -> $backup"
        mv "$INSTALL_DIR" "$backup"
      else
        echo "Target $INSTALL_DIR already exists and is not a git repo. Re-run with --force to back up and replace it." >&2
        exit 1
      fi
    fi

    echo "Cloning $REPO_URL ($BRANCH) -> $INSTALL_DIR..."
    local clone_args=(--branch "$BRANCH")
    case "$REPO_URL" in
      http://*|https://*|git@*|ssh://*)
        clone_args+=(--depth 1)
        ;;
    esac
    git clone "${clone_args[@]}" "$REPO_URL" "$INSTALL_DIR"
    return 0
  fi

  # Fallback when git is unavailable: download tarball from GitHub codeload
  if ! command -v curl >/dev/null 2>&1 || ! command -v tar >/dev/null 2>&1; then
    echo "Neither git nor curl+tar is available to fetch $REPO_URL." >&2
    exit 1
  fi

  local repo_slug
  repo_slug="$(printf '%s' "$REPO_URL" | sed -E 's#^https?://github\.com/##; s#\.git$##; s#/$##')"
  local tarball_url="https://codeload.github.com/${repo_slug}/tar.gz/refs/heads/${BRANCH}"
  local tmp_dir
  tmp_dir="$(mktemp -d)"
  trap 'rm -rf "$tmp_dir"' EXIT

  echo "Downloading archive $tarball_url..."
  curl -fsSL "$tarball_url" -o "$tmp_dir/repo.tar.gz"
  tar -xzf "$tmp_dir/repo.tar.gz" -C "$tmp_dir"
  local extracted
  extracted="$(find "$tmp_dir" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
  if [ -z "$extracted" ] || [ ! -d "$extracted/skills" ]; then
    echo "Downloaded archive did not contain a skills/ directory." >&2
    exit 1
  fi

  if [ -e "$INSTALL_DIR" ]; then
    if [ "$FORCE" -eq 1 ]; then
      local backup="${INSTALL_DIR}.bak.$(date +%Y%m%d%H%M%S)"
      echo "Backing up existing $INSTALL_DIR -> $backup"
      mv "$INSTALL_DIR" "$backup"
    else
      echo "Target $INSTALL_DIR already exists. Re-run with --force to replace it." >&2
      exit 1
    fi
  fi
  mv "$extracted" "$INSTALL_DIR"
}

restore_exec_bits() {
  local skill_dir="$1"
  if [ -d "$skill_dir/scripts" ]; then
    while IFS= read -r -d '' file; do
      local first_line=""
      IFS= read -r first_line < "$file" || true
      case "$first_line" in
        "#!"*)
          chmod +x "$file"
          ;;
      esac
    done < <(find "$skill_dir/scripts" -maxdepth 2 -type f -print0)
  fi
}

link_target() {
  local src="$1"
  local dst="$2"
  mkdir -p "$(dirname "$dst")"

  if [ -e "$dst" ] && [ ! -L "$dst" ]; then
    if [ "$FORCE" -eq 1 ]; then
      local backup="${dst}.bak.$(date +%Y%m%d%H%M%S)"
      echo "Backing up existing directory/file $dst -> $backup"
      mv "$dst" "$backup"
    else
      echo "Target $dst already exists and is not a symlink. Re-run with --force to back up and replace it." >&2
      exit 1
    fi
  fi

  ln -sfn "$src" "$dst"
}

sync_repo

SKILLS_ROOT="$INSTALL_DIR/skills"
if [ ! -d "$SKILLS_ROOT" ]; then
  echo "No skills/ directory found at $SKILLS_ROOT" >&2
  exit 1
fi

if [ "${#REQUESTED_SKILLS[@]}" -eq 0 ]; then
  while IFS= read -r -d '' skill_md; do
    REQUESTED_SKILLS+=("$(basename "$(dirname "$skill_md")")")
  done < <(find "$SKILLS_ROOT" -mindepth 2 -maxdepth 2 -name "SKILL.md" -print0 | sort -z)
fi

if [ "${#REQUESTED_SKILLS[@]}" -eq 0 ]; then
  echo "No skills found to install under $SKILLS_ROOT" >&2
  exit 1
fi

echo ""
echo "Installed skills:"
for skill in "${REQUESTED_SKILLS[@]}"; do
  src_dir="$SKILLS_ROOT/$skill"
  if [ ! -f "$src_dir/SKILL.md" ]; then
    echo "Skill '$skill' not found at $src_dir/SKILL.md" >&2
    exit 1
  fi

  restore_exec_bits "$src_dir"
  agent_link="$AGENTS_SKILLS_DIR/$skill"
  link_target "$src_dir" "$agent_link"
  echo "  - $skill (agy):    $agent_link -> $src_dir"

  if [ "$NO_CLAUDE_LINK" != "1" ]; then
    claude_link="$CLAUDE_SKILLS_DIR/$skill"
    link_target "$agent_link" "$claude_link"
    echo "  - $skill (claude): $claude_link -> $agent_link"
  fi
done

echo ""
echo "Done. Next step: ask your agent (agy / Claude Code / Crabot) to read youtube-analyst/SKILL.md and run setup."
