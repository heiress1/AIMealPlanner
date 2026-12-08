from transformers import pipeline
from PIL import Image
import os

class LeftoverDetector:
    def __init__(self):
        print("Loading food vision model... (this takes a few seconds the first time)")
        # We are using the exact model trained in the Kaggle notebook you found!
        self.pipe = pipeline(
            "image-classification", 
            model="dima806/food_type_image_detection_new",
            device=-1  # Use -1 for CPU, 0 if you have a GPU
        )

    def analyze_plate(self, image_path: str, confidence_threshold: float = 0.20) -> list[str]:
        """
        Takes an image path, detects what food is on the plate.
        Returns a list of detected food labels.
        """
        if not os.path.exists(image_path):
            raise FileNotFoundError(f"Image not found: {image_path}")

        image = Image.open(image_path).convert("RGB")
        
        # Run the model
        results = self.pipe(image)
        
        # Filter out low-confidence predictions (e.g., anything below 70% sure)
        detected_foods = [
            res["label"] for res in results 
            if res["score"] >= confidence_threshold
        ]
        
        return detected_foods