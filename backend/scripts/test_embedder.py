
import asyncio

from app.services.rag.embedder import generate_embedding


async def main():
    sample_text = """
    Issue: Damaged village road.
    Location: Kizhakkambalam, Ernakulam, Kerala.
    Problem: The main road has severe potholes.
    School children and elderly residents are affected.
    Requested action: Repair the damaged road.
    """

    print("Generating embedding...")

    embedding = await generate_embedding(
        sample_text,
    )

    print("\nEmbedding generated successfully!")
    print("Dimensions:", len(embedding))
    print("First 10 values:", embedding[:10])


if __name__ == "__main__":
    asyncio.run(main())
