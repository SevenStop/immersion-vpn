# This file contains the functions to parse the csv from vpngate
import csv
import io
import base64
from typing import List, Dict, Optional

def parse_vpn_servers(response_text: str) -> List[Dict[str, str]]:
    """
    Parse VPN server data from the response text format.
    
    Args:
        response_text (str): The raw text response containing VPN server data
        
    Returns:
        List[Dict[str, str]]: List of dictionaries containing server information
    """
    lines = response_text.strip().split('\n')
    
    # Find the start of the data (after *vpn_servers)
    start_index = -1
    for i, line in enumerate(lines):
        if line.strip().startswith('*vpn_servers'):
            start_index = i + 1
            break
    
    if start_index == -1:
        raise ValueError("Could not find '*vpn_servers' marker in the data")
    
    # Find the end of the data (before the final *)
    end_index = len(lines)
    for i in range(len(lines) - 1, start_index - 1, -1):
        if lines[i].strip() == '*':
            end_index = i
            break
    
    # Extract header and data lines
    if start_index >= len(lines):
        raise ValueError("No data found after '*vpn_servers' marker")
    
    header_line = lines[start_index].strip()
    if not header_line.startswith('#'):
        raise ValueError("Expected header line to start with '#'")
    
    # Remove the '#' from header and split
    headers = header_line[1:].split(',')
    
    # Parse data lines
    servers = []
    for i in range(start_index + 1, end_index):
        line = lines[i].strip()
        if not line or line.startswith('#') or line == '*':
            continue
            
        # Use CSV reader to handle potential commas in quoted fields
        csv_reader = csv.reader(io.StringIO(line))
        try:
            row = next(csv_reader)
            if len(row) == len(headers):
                server_dict = dict(zip(headers, row))
                servers.append(server_dict)
        except (csv.Error, StopIteration):
            # Skip malformed lines
            continue
    
    return servers

def decode_openvpn_config(base64_config: str) -> Optional[str]:
    """
    Decode the base64 encoded OpenVPN configuration.
    
    Args:
        base64_config (str): Base64 encoded OpenVPN config
        
    Returns:
        Optional[str]: Decoded OpenVPN configuration or None if decoding fails
    """
    try:
        decoded_bytes = base64.b64decode(base64_config)
        return decoded_bytes.decode('utf-8')
    except Exception:
        return None


# potentially keep a version of this for filtering later but unused now
def get_usable_servers(servers: List[Dict[str, str]], min_score: int = 1000000) -> List[Dict[str, str]]:
    """
    Filter servers to get only usable ones based on score and other criteria.
    
    Args:
        servers (List[Dict[str, str]]): List of server dictionaries
        min_score (int): Minimum score threshold for server selection
        
    Returns:
        List[Dict[str, str]]: Filtered list of usable servers
    """
    usable_servers = []
    
    for server in servers:
        try:
            score = int(server.get('Score', 0))
            uptime = int(server.get('Uptime', 0))
            
            # Filter criteria: good score, reasonable uptime, has config data
            if (score >= min_score and 
                uptime > 0 and 
                server.get('OpenVPN_ConfigData_Base64', '').strip()):
                
                usable_servers.append(server)
        except (ValueError, TypeError):
            # Skip servers with invalid numeric data
            continue
    
    # Sort by score (higher is better)
    usable_servers.sort(key=lambda x: int(x.get('Score', 0)), reverse=True)
    
    return usable_servers