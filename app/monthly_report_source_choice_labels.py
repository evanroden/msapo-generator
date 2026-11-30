"""Distinct display labels for source IDs; no source or selection mutation."""
from collections import Counter


def source_choice_labels(filenames):
    """Keep unique names exact; disambiguate duplicate names deterministically.

    Streamlit selectboxes round-trip formatted strings, not option indexes.
    Reserve every original name so a suffix cannot collide with another file.
    """
    counts = Counter(filenames.values())
    labels = {identity: name for identity, name in filenames.items()
              if counts[name] == 1}
    used = set(filenames.values())
    for identity in sorted(filenames):
        name = filenames[identity]
        if counts[name] == 1:
            continue
        label = name + " · source " + identity[:12]
        if label in used:
            label = name + " · source " + identity
        while label in used:
            label += " ·"
        labels[identity] = label
        used.add(label)
    return labels
