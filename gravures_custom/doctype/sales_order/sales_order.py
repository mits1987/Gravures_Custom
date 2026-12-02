# Copyright (c) 2024, Kreativ Gravures and contributors
# For license information, please see license.txt

import frappe
from erpnext.selling.doctype.sales_order.sales_order import SalesOrder as ERPSalesOrder
import base64
from io import BytesIO

try:
    from barcode import Code128
    from barcode.writer import ImageWriter
except ImportError:
    Code128 = None
    ImageWriter = None


class SalesOrder(ERPSalesOrder):
    def get_job_card_barcode(self):
        """
        Get 2D Barcode (Code128) for Job Card print format.
        Only encodes the Sales Order number.
        Returns base64 encoded barcode image (wider for better scanning).
        """
        return self.get_barcode_base64(size=600)
    
    def get_barcode_base64(self, size=600):
        """
        Generate Code128 barcode as base64 string for this Sales Order.
        Only encodes the Sales Order number.
        
        Args:
            size: Width of the barcode in pixels (default 600px for better scanning)
        
        Returns:
            base64 encoded string of the barcode image
        """
        # Data to encode: Only Sales Order name
        data = self.name
        
        return self._generate_barcode_base64(data, size)
    
    def _generate_barcode_base64(self, data, size=100):
        """Generate Code128 barcode as base64 string."""
        if Code128 is None or ImageWriter is None:
            frappe.throw("barcode library not installed. Please install: pip install python-barcode")
        
        # Code128 barcode
        barcode_obj = Code128(data, writer=ImageWriter())
        
        # Configure options for small barcode
        module_width = max(0.1, size / 1000.0)
        options = {
            "module_width": module_width,
            "module_height": 20.0,
            "quiet_zone": 2.0,
            "font_size": 1,  # Minimal font size (0 causes error)
            "text_distance": 0,
            "background": "white",
            "foreground": "black",
            "write_text": False,  # Don't render text below barcode
        }
        
        # Generate barcode
        buffer = BytesIO()
        barcode_obj.write(buffer, options=options)
        
        # Convert to base64
        buffer.seek(0)
        img_base64 = base64.b64encode(buffer.getvalue()).decode("utf-8")
        
        return f"data:image/png;base64,{img_base64}"