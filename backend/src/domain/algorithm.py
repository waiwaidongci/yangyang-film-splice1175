"""Choose scanning routes with an auditable depth-limited, pruned decision tree."""
import numpy as np
from sklearn.metrics import confusion_matrix, recall_score
from sklearn.model_selection import train_test_split
from sklearn.tree import DecisionTreeClassifier, export_text

from src.domain.numeric import binary_labels, matrix, number


FIELDS = ["seam_um", "curl_mm", "adhesive_score"]


def evaluate(rows, params):
    data = matrix(rows, FIELDS)
    labels = binary_labels(rows, "slow_lane")
    train, test = train_test_split(np.arange(len(rows)), test_size=0.25, stratify=labels, random_state=43)
    model = DecisionTreeClassifier(
        max_depth=params.max_depth, min_samples_leaf=4, ccp_alpha=0.006, class_weight="balanced", random_state=18,
    ).fit(data[train], labels[train])
    probabilities = model.predict_proba(data[test])[:, 1]
    prediction = probabilities >= 0.5
    return {
        "metrics": {"holdout_recall": number(recall_score(labels[test], prediction)), "leaves": int(model.get_n_leaves())},
        "diagnostics": {
            "rules": export_text(model, feature_names=FIELDS),
            "confusion_matrix_tn_fp_fn_tp": confusion_matrix(labels[test], prediction, labels=[0, 1]).ravel().tolist(),
        },
        "records": [
            {"id": rows[i]["id"], "probability_slow_lane": number(score), "route": "slow" if score >= 0.5 else "standard",
             "observed_slow_lane": int(labels[i]), "review": bool(0.3 <= score <= 0.7 or (labels[i] and score < 0.5))}
            for i, score in zip(test, probabilities)
        ],
    }
