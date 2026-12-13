
import asyncio

from app.services.supabase import (
    search_similar_petitions,
    get_historical_decisions,
)


async def main():

    print("\n--- Testing Supabase RAG repository ---")

    # Test 1: Similarity search.
    # The embeddings table is currently empty, so we expect [].
    print("\n1. Testing similarity search...")

    test_embedding = [0.0] * 1024

    similar_petitions = await search_similar_petitions(
        embedding=test_embedding,
        top_k=5,
    )

    print("Similarity search successful.")
    print("Retrieved petitions:", similar_petitions)

    # Test 2: Historical decision lookup.
    # Use an ID that should not exist.
    print("\n2. Testing historical decision lookup...")

    decisions = await get_historical_decisions(
        petition_ids=[2147483000]
    )

    print("Historical lookup successful.")
    print("Retrieved decisions:", decisions)

    print("\nAll repository read tests completed successfully.")


if __name__ == "__main__":
    asyncio.run(main())
