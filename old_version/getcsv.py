# This file contains logic to scrape the csv data fro vpn gate
import requests

def fetch_vpngate_csv(url="http://www.vpngate.net/api/iphone/"):
    """
    Fetches the VPN Gate CSV data from the provided URL.

    Args:
        url (str): The URL of the VPN Gate CSV API.

    Returns:
        str: The raw CSV data as a string, or None if an error occurs.
    """
    try:
        response = requests.get(url, timeout=10) # 10-second timeout
        response.raise_for_status()  # Raise an HTTPError for bad responses (4xx or 5xx)
        return response.text
    except requests.exceptions.RequestException as e:
        print(f"Error fetching VPN Gate CSV: {e}")
        return None
