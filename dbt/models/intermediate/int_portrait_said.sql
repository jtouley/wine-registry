-- What is said of each wine at that level (macros/portrait.sql).
{{ portrait_said(
    ref('int_portrait_evidence'), ref('int_portrait_levels'), ref('int_portrait_subjects'), var("portrait")
) }}
