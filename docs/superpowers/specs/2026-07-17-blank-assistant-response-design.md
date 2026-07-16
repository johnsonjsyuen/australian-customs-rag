# Blank assistant response UI design

## Goal

Ensure a completed assistant message never appears as an unexplained blank area in the conversation. When a non-failed assistant message has empty or whitespace-only content, display a short fallback: “No response — I couldn’t answer this.”

## Scope

Apply the fallback at the message rendering boundary in `ConversationPane` so it covers both newly completed turns and persisted conversation history without changing stored response data.

The fallback applies only when all of the following are true:

- the message role is `assistant`;
- the message is not marked as failed; and
- `content.trim()` is empty.

Failed assistant messages retain the existing failed-message presentation. Non-empty failed responses, stream error cards, user messages, citations, warnings, and research-date badges remain unchanged.

## Alternatives considered

1. Render-boundary fallback (selected): keeps presentation behavior in the UI, fixes existing saved messages, and does not disguise an empty value as model-generated content.
2. Frontend API normalization: would mix presentation copy into transport data and make the fallback indistinguishable from the stored answer.
3. Backend substitution: would mutate persisted research content and exceed the requested UI-only scope.

## Testing

Add focused component-level regression coverage that proves:

- a completed assistant message with empty or whitespace-only content displays the fallback;
- a failed blank assistant message continues to use the existing failure presentation and does not display the blank-response fallback; and
- existing non-empty assistant messages continue to render normally through the Markdown renderer.

