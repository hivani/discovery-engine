#!/usr/bin/env bash
# Prints only the number of findings; never prints the user's name or any matched text.
set -u
cd "$(dirname "$0")/.." || exit 1

findings=0
count_matches() {
  local pattern="$1"
  local n
  n=$(grep -RIl -E "$pattern" web/ 2>/dev/null | wc -l | tr -d ' ')
  findings=$((findings + n))
}

count_matches 'gsk_|AIza|sk-'
count_matches '/Users/'
count_matches '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'
count_matches '(GROQ_API_KEY|GEMINI_API_KEY)='

git_name=$(git config user.name 2>/dev/null || true)
machine_user=$(whoami 2>/dev/null || true)
for name in "$git_name" "$machine_user"; do
  if [ -n "$name" ]; then
    n=$(grep -RIl -F -- "$name" web/ 2>/dev/null | wc -l | tr -d ' ')
    findings=$((findings + n))
  fi
done

echo "PRIVACY SCAN: $findings findings"
if [ "$findings" -gt 0 ]; then exit 1; fi
exit 0
