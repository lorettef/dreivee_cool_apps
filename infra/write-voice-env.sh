#!/usr/bin/env bash
set -euo pipefail
umask 077

destination=${1:?Voice environment file required}

declare -A values=()
names=(GROQ_API_KEY FISH_AUDIO_API_KEY OPENAI_API_KEY OPENAI_MODEL DEEPSEEK_API_KEY DEEPSEEK_MODEL)
for name in "${names[@]}"; do
  if ! IFS= read -r value || [[ $value == *$'\r'* ]]; then
    printf 'Expected a single-line value for %s.\n' "$name" >&2
    exit 1
  fi
  values[$name]=$value
done

for name in GROQ_API_KEY FISH_AUDIO_API_KEY; do
  if [[ ${values[$name]} != *[![:space:]]* ]]; then
    printf 'Expected a non-empty value for %s.\n' "$name" >&2
    exit 1
  fi
done

if [[ ${values[DEEPSEEK_API_KEY]} != *[![:space:]]* ]] &&
   [[ ${values[OPENAI_API_KEY]} != *[![:space:]]* || ${values[OPENAI_MODEL]} != *[![:space:]]* ]]; then
  echo 'Configure DEEPSEEK_API_KEY or both OPENAI_API_KEY and OPENAI_MODEL.' >&2
  exit 1
fi

settings=()
for name in "${names[@]}"; do
  settings+=("$name=${values[$name]}")
done
printf '%s\n' "${settings[@]}" > "$destination"
