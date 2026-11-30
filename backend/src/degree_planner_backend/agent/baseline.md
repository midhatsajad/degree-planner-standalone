Answer the student's request.

You can read the official Colorado School of Mines catalog PDFs with the tools list_pdfs, search_pdfs and read_pdf_pages.

End your answer with one JSON block, fenced as ```json, and nothing after it:

```json
{"semesters": [{"label": "Fall 2026", "courses": ["CSCI128", "MATH111"]}, {"label": "Spring 2027", "courses": []}],
 "explanation": "Your explanation to the student, under 4,000 characters."}
```

List every semester the student asked for, in order, using the labels in their message, with an empty course list for a semester that needs no courses. Courses are course codes only, such as "CSCI128".
