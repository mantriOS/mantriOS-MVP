
import asyncio
import json
import logging

from app.services.rag.summarizer import (
    generate_canonical_representation,
)

logging.basicConfig(level=logging.INFO)


async def main():
    subject = "ഞങ്ങളുടെ ഗ്രാമത്തിലെ റോഡ് തകർന്ന നിലയിൽ"

    body = """
    സർ,

ഞങ്ങളുടെ കിഴക്കമ്പലം ഗ്രാമത്തിലെ പ്രധാന റോഡ് കഴിഞ്ഞ
മൂന്ന് മാസമായി തകർന്നുകിടക്കുകയാണ്. റോഡിൽ വലിയ
കുഴികൾ രൂപപ്പെട്ടതിനാൽ വാഹനങ്ങൾക്കും കാൽനടയാത്രക്കാർക്കും
യാത്ര ചെയ്യാൻ വളരെ ബുദ്ധിമുട്ടാണ്.

സ്കൂൾ കുട്ടികൾക്കും പ്രായമായവർക്കും ഇത് വലിയ
ബുദ്ധിമുട്ടുണ്ടാക്കുന്നു. അതിനാൽ റോഡ് എത്രയും വേഗം
നന്നാക്കുന്നതിനുള്ള നടപടി സ്വീകരിക്കണമെന്ന് അപേക്ഷിക്കുന്നു.

സ്ഥലം: കിഴക്കമ്പലം ഗ്രാമം, എറണാകുളം ജില്ല, കേരളം.

    Thank you.
    """

    result = await generate_canonical_representation(
        subject=subject,
        body=body,
    )

    print("\n========== CANONICAL JSON ==========\n")
    print(json.dumps(
        result["canonical_data"],
        indent=4,
        ensure_ascii=False,
    ))

    print("\n========== CANONICAL TEXT ==========\n")
    print(result["canonical_text"])


if __name__ == "__main__":
    asyncio.run(main())
